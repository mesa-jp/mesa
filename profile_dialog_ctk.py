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
import tkinter.font as tkfont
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
)
from app_paths import get_keyring_service_name, get_app_icon_path
from ime_helper import setup_ime_font
from app_logger import setup_logger
from config_manager import (
    DEFAULT_TEST_MODEL,
    DEFAULT_PRODUCTION_MODEL,
    get_default_model_for_env,
)
from model_catalog import get_provider_model_candidates, get_verified_models_note

DEFAULT_JP_FONT = "Yu Gothic UI"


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
    return s


_RE_SAFE_MODEL = re.compile(r'^[a-zA-Z0-9._-]{1,64}$')
_RE_SAFE_REGION = re.compile(r'^[a-zA-Z0-9-]{1,32}$')
_ALLOWED_PROVIDERS = ("google_ai_studio", "vertex_ai")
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
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            timeout=5,
            check=False,
        )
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
            text_color="#212121",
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
            fg_color="#ffffff",
            hover_color="#e3f2fd",
            text_color="#1565c0",
            border_color="#1976d2",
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
            fg_color="#f5f5f5",
            hover_color="#e0e0e0",
            text_color="#424242",
            border_color="#bdbdbd",
            border_width=1,
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            command=self._on_cancel,
        ).pack(side="right")

        # モーダル制御 (テスト実行時は待機をスキップ)
        if not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules:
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
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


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
        self.error_detail = error_detail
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
        self.configure(fg_color="#f5f6f8")

        # コンテンツフレーム
        content_frame = ctk.CTkFrame(self, fg_color="#ffffff", corner_radius=6, border_color="#e0e0e0", border_width=1)
        content_frame.pack(fill="both", expand=True, padx=16, pady=(16, 12))

        # アイコン・タイトルヘッダ
        header_text = "【プロファイル設定ファイル破損検知】" if status == "corrupt" else "【DPAPI復号エラー — 実行環境をご確認ください】"
        header_color = "#d32f2f" if status == "corrupt" else "#e65100"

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
                f"詳細: {error_detail or 'ファイル構文不正'}\n\n"
                "原本データを保全するため、以下のバックアップファイルを作成・維持しています:\n"
                f"  {bname}\n\n"
                "新しいプロファイル設定を作成することで、MeSAの設定を再構築できます。\n"
                "※以前の設定（プロファイル名、設定項目等）は自動的には復元されません。"
            )
        else:
            bname = os.path.basename(backup_path) if backup_path else "（退避ファイル未作成）"
            msg = (
                "接続設定ファイル (profiles.dat) の復号に失敗しました。\n"
                f"詳細: {error_detail or 'DPAPI復号処理失敗'}\n\n"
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
            text_color="#212121",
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
                fg_color="#f5f5f5",
                hover_color="#e0e0e0",
                text_color="#424242",
                border_color="#bdbdbd",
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
                fg_color="#1976d2",
                hover_color="#1565c0",
                text_color="#ffffff",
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
                fg_color="#1976d2",
                hover_color="#1565c0",
                text_color="#ffffff",
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
                command=self._on_cancel,
            ).pack(side="left")

            ctk.CTkButton(
                btn_frame,
                text="理解した上で新規作成へ進む",
                width=200,
                height=32,
                fg_color="#f5f5f5",
                hover_color="#ffebee",
                text_color="#d32f2f",
                border_color="#d32f2f",
                border_width=1,
                corner_radius=4,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
                command=self._on_recreate,
            ).pack(side="right")

        if not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules:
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
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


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
        self.configure(fg_color="#f5f6f8")

        content_frame = ctk.CTkFrame(self, fg_color="#ffffff", corner_radius=6, border_color="#e0e0e0", border_width=1)
        content_frame.pack(fill="both", expand=True, padx=16, pady=(16, 12))

        ctk.CTkLabel(
            content_frame,
            text="⚠️ プロファイル設定の新規作成の確認",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
            text_color="#d32f2f",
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
            text_color="#212121",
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
            fg_color="#f5f5f5",
            hover_color="#e0e0e0",
            text_color="#424242",
            border_color="#bdbdbd",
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
            fg_color="#d32f2f",
            hover_color="#b71c1c",
            text_color="#ffffff",
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            command=self._on_confirm,
        ).pack(side="right")

        if not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules:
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
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


class ProfileSettingsDialog(ctk.CTkToplevel):
    """CustomTkinter 版 AI接続プロファイル設定ダイアログ"""

    def __init__(self, parent, config_manager=None, on_profile_activated=None):
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager
        self.on_profile_activated = on_profile_activated

        self.title("🌐 AI接続プロファイル設定")
        self.geometry("780x510")
        self.minsize(740, 480)
        self.configure(fg_color="#f5f6f8")

        # アプリアイコン (.ico) の設定
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # モーダル設定
        self.transient(parent)
        self.grab_set()

        # プロファイルデータの読み込みと復旧チェック
        if not self._load_profiles_with_recovery():
            self.withdraw()
            self.grab_release()
            self.destroy()
            if hasattr(self.parent, "status_label"):
                try:
                    self.parent.status_label.configure(
                        text="接続プロファイルの設定確認がキャンセルされました（必要に応じて手動で設定ファイルを修正してください）"
                    )
                except Exception:
                    pass
            return

        if not self.profiles:
            self._create_default_profile_list()

        # 変更追跡
        self.initial_profiles_json = json.dumps(self.profiles, sort_keys=True)
        self.pending_api_keys = {}  # credential_ref -> new_plain_key
        self.pending_delete_credentials = set()  # credential_refs to delete on commit
        self._is_testing = False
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
            if not os.environ.get("MESA_TEST_MODE") and "unittest" not in sys.modules:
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
            err = details.get("error", "未対応のプロファイル設定バージョンです。最新版のMeSAをご利用ください。")
            msg = (
                "【未対応バージョン検知】\n\n"
                f"{err}\n\n"
                "※この設定ファイルはより新しいバージョンのMeSAで作成された可能性があります。\n"
                "原本保全のため、旧版からの新規作成・初期化・通常保存は禁止されています (Fail-Closed)。\n"
                "最新版のMeSAをご利用ください。"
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
                messagebox.showerror(
                    "新規作成エラー",
                    f"プロファイル設定の新規作成に失敗しました:\n{exc}\n\n※原本ファイルおよび退避ファイルは保全されています。",
                    parent=self.parent or self,
                )
                return False

        if status == "io_error":
            # IO_ERROR: ファイルアクセス・権限障害 (新規作成禁止)
            err = details.get("error", "I/Oエラー")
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
            err = details.get("message") or details.get("error") or "本番環境で国内（東京/大阪）以外のリージョンが指定されています。"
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
            fg_color="#ffffff",
            border_color="#616161",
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
            text_color="#424242",
            anchor="w",
        )
        lbl_list_title.grid(row=0, column=0, padx=8, pady=(6, 4), sticky="w")

        list_scroll_frame = tk.Frame(left_container, bg="#ffffff")
        list_scroll_frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=(0, 4))

        self.list_scrollbar = ttk.Scrollbar(list_scroll_frame, orient="vertical")
        self.profile_listbox = tk.Listbox(
            list_scroll_frame,
            font=(DEFAULT_JP_FONT, 10),
            selectbackground="#e3f2fd",
            selectforeground="#0d47a1",
            background="#ffffff",
            foreground="#212121",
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
            fg_color="#f5f7fa",
            border_color="#d0d7de",
            border_width=1,
            corner_radius=4,
        )
        verified_note_frame.grid(row=2, column=0, padx=6, pady=(2, 6), sticky="ew")
        verified_note_frame.grid_columnconfigure(0, weight=1)

        self.lbl_verified_models_note = ctk.CTkLabel(
            verified_note_frame,
            text=get_verified_models_note(),
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color="#263238",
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
            fg_color="#fafafa",
            border_color="#616161",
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
            text_color="#212121",
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.edit_name = ctk.CTkEntry(
            self.form_container,
            height=30,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color="#ffffff",
            text_color="#212121",
            border_color="#757575",
            border_width=1,
        )
        self.edit_name.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="ew")
        self.edit_name.bind("<KeyRelease>", self._on_name_text_changed)
        setup_ime_font(self.edit_name)
        r += 1

        # 環境種別
        ctk.CTkLabel(
            self.form_container,
            text="環境種別:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.combo_env = ctk.CTkOptionMenu(
            self.form_container,
            height=30,
            values=["テスト環境 (実験・プロンプト検証)", "本番環境 (Vertex AI 国内限定)"],
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color="#ffffff",
            text_color="#212121",
            button_color="#e0e0e0",
            button_hover_color="#bdbdbd",
            dropdown_fg_color="#ffffff",
            dropdown_text_color="#212121",
            command=self._on_env_changed,
        )
        self.combo_env.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        r += 1

        # プロバイダー (TEST時プルダウン、PROD時固定ラベル)
        self.lbl_provider_title = ctk.CTkLabel(
            self.form_container,
            text="プロバイダー:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
            anchor="w",
        )
        self.lbl_provider_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.provider_frame = ctk.CTkFrame(self.form_container, fg_color="transparent")
        self.provider_frame.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.provider_frame.grid_columnconfigure(0, weight=1)

        self.combo_provider = ctk.CTkOptionMenu(
            self.provider_frame,
            height=30,
            values=["Google AI Studio", "Vertex AI"],
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color="#ffffff",
            text_color="#212121",
            button_color="#e0e0e0",
            button_hover_color="#bdbdbd",
            dropdown_fg_color="#ffffff",
            dropdown_text_color="#212121",
            command=self._on_provider_changed,
        )
        self.combo_provider.grid(row=0, column=0, sticky="ew")

        self.lbl_provider_fixed = ctk.CTkLabel(
            self.provider_frame,
            text="Vertex AI (本番固定)",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#1565c0",
            anchor="w",
        )
        r += 1

        # モデル名 (候補選択＋手書き自由入力の両対応)
        ctk.CTkLabel(
            self.form_container,
            text="モデル:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.edit_model = EditableModelComboBox(
            self.form_container,
            height=30,
            values=get_provider_model_candidates("google_ai_studio"),
            command=self._on_model_combo_selected,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color="#ffffff",
            text_color="#212121",
            button_color="#e0e0e0",
            button_hover_color="#bdbdbd",
            dropdown_fg_color="#ffffff",
            dropdown_text_color="#212121",
            border_color="#757575",
            border_width=1,
            state="normal",
        )
        self.edit_model.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_model.bind("<KeyRelease>", self._on_model_text_changed)
        setup_ime_font(self.edit_model)
        r += 1

        # リージョン (Vertex AI のみ)
        self.lbl_region_title = ctk.CTkLabel(
            self.form_container,
            text="リージョン:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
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
            fg_color="#ffffff",
            text_color="#212121",
            button_color="#e0e0e0",
            button_hover_color="#bdbdbd",
            dropdown_fg_color="#ffffff",
            dropdown_text_color="#212121",
            border_color="#757575",
            border_width=1,
        )
        self.combo_region.grid(row=r, column=1, padx=(0, 12), pady=4, sticky="ew")
        setup_ime_font(self.combo_region)
        r += 1

        # 認証方式 (自動表示)
        ctk.CTkLabel(
            self.form_container,
            text="認証方式 (自動):",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
            anchor="w",
        ).grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")
        self.lbl_auth_type = ctk.CTkLabel(
            self.form_container,
            text="APIキー認証",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#1565c0",
            anchor="w",
        )
        self.lbl_auth_type.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="w")
        r += 1

        # ADC認証操作ボタン行 (Vertex AI のみ表示)
        self.lbl_adc_action_title = ctk.CTkLabel(
            self.form_container,
            text="ADC認証操作:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color="#212121",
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
            fg_color="#ffffff",
            hover_color="#e3f2fd",
            text_color="#1565c0",
            border_color="#1976d2",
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
            fg_color="#ffffff",
            hover_color="#ffebee",
            text_color="#c62828",
            border_color="#e57373",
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
            text_color="#212121",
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
            fg_color="#ffffff",
            text_color="#212121",
            border_color="#757575",
            border_width=1,
        )
        self.edit_project.grid(row=0, column=0, padx=(0, 6), sticky="ew")
        self.edit_project.bind("<KeyRelease>", self._on_project_text_changed)
        setup_ime_font(self.edit_project)

        self.btn_toggle_project = ctk.CTkButton(
            self.project_frame,
            text="表示",
            width=50,
            height=28,
            fg_color="#f5f5f5",
            hover_color="#e0e0e0",
            text_color="#424242",
            border_color="#bdbdbd",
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
            text_color="#212121",
            anchor="w",
        )
        self.lbl_apikey_title.grid(row=r, column=0, padx=(12, 6), pady=6, sticky="w")

        self.edit_apikey = ctk.CTkEntry(
            self.form_container,
            height=30,
            show="*",
            placeholder_text="APIキーを入力してください",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color="#ffffff",
            text_color="#212121",
            border_color="#757575",
            border_width=1,
        )
        self.edit_apikey.grid(row=r, column=1, padx=(0, 12), pady=6, sticky="ew")
        self.edit_apikey.bind("<KeyRelease>", self._on_apikey_text_changed)
        setup_ime_font(self.edit_apikey)
        r += 1

        # 縦方向の伸縮余白（環境切り替え等で項目数が変化しても下部ボックスを最下部に完全固定）
        self.form_container.grid_rowconfigure(r, weight=1)
        r += 1

        # 右ペイン下部: 認証ステータス ＆ 接続テスト (位置固定・外枠との余白調和)
        self.right_bottom_frame = ctk.CTkFrame(
            self.form_container,
            fg_color="#f5f5f5",
            border_color="#cfd8dc",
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
            text_color="#212121",
        ).pack(side="left", padx=(0, 6))

        self.api_status_canvas = tk.Canvas(
            self.status_container,
            width=18,
            height=18,
            bg="#f5f5f5",
            highlightthickness=0,
            bd=0,
        )
        self.api_status_canvas.pack(side="left", padx=(0, 6))

        self.lbl_api_status = ctk.CTkLabel(
            self.status_container,
            text="未設定",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color="#757575",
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
            fg_color="#ffffff",
            hover_color="#e3f2fd",
            text_color="#0d47a1",
            border_color="#1976d2",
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
            fg_color="#fafafa",
            hover_color="#e0e0e0",
            text_color="#212121",
            border_color="#616161",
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
            fg_color="#fafafa",
            hover_color="#e0e0e0",
            text_color="#212121",
            border_color="#616161",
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
            fg_color="#fafafa",
            hover_color="#ffebee",
            text_color="#c62828",
            border_color="#616161",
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
            fg_color="#e3f2fd",
            hover_color="#bbdefb",
            text_color="#0d47a1",
            border_color="#1976d2",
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
            fg_color="#388e3c",
            hover_color="#2e7d32",
            text_color="#ffffff",
            corner_radius=4,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            command=self.save_settings_in_place,
        )
        self.btn_save_keep.grid(row=0, column=0, sticky="w")

        self.btn_cancel = ctk.CTkButton(
            bottom_bar,
            text="保存せずに閉じる",
            height=36,
            fg_color="#f5f5f5",
            hover_color="#e0e0e0",
            text_color="#424242",
            border_color="#bdbdbd",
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
            fg_color="#1976d2",
            hover_color="#1565c0",
            text_color="#ffffff",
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

    def _draw_api_status_dot(self, color: str):
        """14px ベクター円ステータスインジケーターの描画 (18x18 Canvas)"""
        self.api_status_canvas.delete("all")
        self.api_status_canvas.create_oval(
            2, 2, 16, 16,
            fill=color,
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
                fg_color="#e8f5e9",
                hover_color="#c8e6c9",
                text_color="#2e7d32",
                border_color="#81c784",
            )
        else:
            self.btn_activate.configure(
                text="★ この接続先を使用する",
                fg_color="#e3f2fd",
                hover_color="#bbdefb",
                text_color="#0d47a1",
                border_color="#1976d2",
            )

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
                return "#757575"  # 未設定: 灰色
        elif prov == "vertex_ai":
            proj = p.get("project_id", "").strip()
            if not proj:
                return "#757575"  # 未設定: 灰色

        if status == "verified":
            if p.get("model_match_status") == "mismatch":
                return "#8e24aa"  # 別モデル動作中: 紫色
            return "#1b5e20"  # 成功済み: 深緑
        elif status == "failed":
            return "#c62828"  # 失敗: 赤色
        else:
            return "#b26a00"  # 未検証: 濃い琥珀/黄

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
        """リージョン選択文字列から地域コード ('asia-northeast1', 'global' など) を抽出（自由入力対応）"""
        raw = self.combo_region.get().strip()
        if "asia-northeast2" in raw:
            return "asia-northeast2"
        if "asia-northeast1" in raw:
            return "asia-northeast1"
        if "global" in raw.lower():
            return "global"
        if "(" in raw:
            return raw.split("(")[0].strip()
        return raw or "asia-northeast1"

    def _on_env_changed(self, choice, reset_region=True):
        if "本番環境" in choice or choice == "PRODUCTION":
            is_prod = True
            is_test = False
            new_env = "PRODUCTION"
        elif "テスト環境" in choice or choice == "TEST":
            is_prod = False
            is_test = True
            new_env = "TEST"
        else:
            is_prod = False
            is_test = False
            new_env = choice.strip() if choice else "UNCONFIGURED"

        # メモリ上の選択中プロファイルへ即時反映 (未保存状態のまま維持)
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        old_env = None
        if idx is not None and 0 <= idx < len(self.profiles):
            old_env = self.profiles[idx].get("environment")
            self.profiles[idx]["environment"] = new_env
            if is_prod:
                self.profiles[idx]["provider"] = "vertex_ai"
                self.profiles[idx]["auth_type"] = "adc"
                if not self.profiles[idx].get("region"):
                    self.profiles[idx]["region"] = "asia-northeast1"

        if is_prod:
            self.combo_provider.grid_remove()
            self.lbl_provider_fixed.grid(row=0, column=0, sticky="w")
            self.lbl_region_title.grid()
            self.combo_region.grid()
            # 本番環境: 国内2拠点のみに制限
            self.combo_region.configure(
                values=[
                    "asia-northeast1 (東京) [本番推奨・国内限定]",
                    "asia-northeast2 (大阪) [国内・現在Gemini未提供]",
                ],
                state="readonly",
            )
            if reset_region:
                self.combo_region.set("asia-northeast1 (東京) [本番推奨・国内限定]")
            self.lbl_auth_type.configure(text="Google Cloud認証 (ADC)", text_color="#2e7d32")
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid()
                self.adc_action_frame.grid()
            self.lbl_project_title.grid()
            self.project_frame.grid()
            self.lbl_apikey_title.grid_remove()
            self.edit_apikey.grid_remove()
            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("vertex_ai"))
        else:
            self.lbl_provider_fixed.grid_remove()
            self.combo_provider.grid(row=0, column=0, sticky="ew")
            # テスト環境: 自由入力許可（東京、大阪、グローバルの順）
            self.combo_region.configure(
                values=[
                    "asia-northeast1 (東京) [本番推奨・国内限定]",
                    "asia-northeast2 (大阪) [国内・現在Gemini未提供]",
                    "global (グローバル) [TEST専用・自動負荷分散]",
                ],
                state="normal",
            )
            self._on_provider_changed(self.combo_provider.get())

        # ユーザーによるGUI環境切り替え時のみモデルを適切に更新（フォームロード時 reset_region=False は除外）
        if reset_region and hasattr(self, "edit_model") and self.edit_model:
            cur_model = self.edit_model.get().strip()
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

        try:
            default_model = get_default_model_for_env(env)
        except ValueError:
            default_model = ""

        if choice == "Google AI Studio":
            self.lbl_region_title.grid_remove()
            self.combo_region.grid_remove()
            self.lbl_auth_type.configure(text="APIキー認証", text_color="#1565c0")
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid_remove()
                self.adc_action_frame.grid_remove()
            self.lbl_project_title.grid_remove()
            self.project_frame.grid_remove()
            self.lbl_apikey_title.grid()
            self.edit_apikey.grid()

            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("google_ai_studio"))

            cur_model = self.edit_model.get().strip() if hasattr(self, "edit_model") and self.edit_model else ""
            if not cur_model and default_model and hasattr(self, "edit_model") and self.edit_model:
                self.edit_model.delete(0, "end")
                self.edit_model.insert(0, default_model)
        else:  # Vertex AI
            self.lbl_region_title.grid()
            self.combo_region.grid()
            self.lbl_auth_type.configure(text="Google Cloud認証 (ADC)", text_color="#2e7d32")
            if hasattr(self, "lbl_adc_action_title") and hasattr(self, "adc_action_frame"):
                self.lbl_adc_action_title.grid()
                self.adc_action_frame.grid()
            self.lbl_project_title.grid()
            self.project_frame.grid()
            self.lbl_apikey_title.grid_remove()
            self.edit_apikey.grid_remove()

            if hasattr(self, "edit_model") and isinstance(self.edit_model, ctk.CTkComboBox):
                self.edit_model.configure(values=get_provider_model_candidates("vertex_ai"))

            cur_model = self.edit_model.get().strip() if hasattr(self, "edit_model") and self.edit_model else ""
            if not cur_model and default_model and hasattr(self, "edit_model") and self.edit_model:
                self.edit_model.delete(0, "end")
                self.edit_model.insert(0, default_model)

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
                    saved_key = keyring.get_password(get_keyring_service_name(), ref)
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

    def _update_status_display_for_current(self):
        idx = getattr(self, "current_profile_index", None)
        if idx is None:
            idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            return
        p = self.profiles[idx]
        status = p.get("api_verification_status", "unset")
        env = "PRODUCTION" if "本番環境" in self.combo_env.get() else "TEST"
        prov = "vertex_ai" if (env == "PRODUCTION" or self.combo_provider.get() == "Vertex AI") else "google_ai_studio"

        latency_str = f" / 応答{p['last_latency']}" if p.get("last_latency") else ""
        match_status = p.get("model_match_status", "")
        actual_model = p.get("last_actual_model", "")
        if prov == "vertex_ai":
            proj = self.edit_project.get().strip() or p.get("project_id", "").strip()
            if not proj:
                self._draw_api_status_dot("#9e9e9e")
                self.lbl_api_status.configure(
                    text="未設定 (プロジェクトIDを入力してください)", text_color="#757575"
                )
            elif status == "verified":
                if match_status == "mismatch" and actual_model:
                    self._draw_api_status_dot("#8e24aa")
                    self.lbl_api_status.configure(
                        text=f"接続成功 (別モデルで自動処理: {actual_model}{latency_str})",
                        text_color="#8e24aa",
                    )
                elif match_status == "unconfirmed":
                    self._draw_api_status_dot("#2e7d32")
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (ADC認証 / 実処理モデル未確認{latency_str})",
                        text_color="#2e7d32",
                    )
                else:
                    self._draw_api_status_dot("#2e7d32")
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (ADC認証{latency_str})", text_color="#2e7d32"
                    )
            elif status == "failed":
                self._draw_api_status_dot("#c62828")
                self.lbl_api_status.configure(
                    text="接続テスト失敗 (認証または設定エラー)", text_color="#c62828"
                )
            else:
                self._draw_api_status_dot("#f57f17")
                self.lbl_api_status.configure(
                    text="未検証 (「接続テスト」を行ってください)", text_color="#f57f17"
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
            self._draw_api_status_dot("#9e9e9e")
            self.lbl_api_status.configure(
                text="未設定 (APIキーを入力してください)", text_color="#757575"
            )
            self.edit_apikey.configure(placeholder_text="APIキーを入力してください")
        else:
            self.edit_apikey.configure(placeholder_text="[登録済] 変更時のみ入力")
            if status == "verified":
                if match_status == "mismatch" and actual_model:
                    self._draw_api_status_dot("#8e24aa")
                    self.lbl_api_status.configure(
                        text=f"接続成功 (別モデルで自動処理: {actual_model}{latency_str})",
                        text_color="#8e24aa",
                    )
                elif match_status == "unconfirmed":
                    self._draw_api_status_dot("#2e7d32")
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (APIキー認証 / 実処理モデル未確認{latency_str})",
                        text_color="#2e7d32",
                    )
                else:
                    self._draw_api_status_dot("#2e7d32")
                    self.lbl_api_status.configure(
                        text=f"接続テスト成功 (APIキー認証{latency_str})", text_color="#2e7d32"
                    )
            elif status == "failed":
                self._draw_api_status_dot("#c62828")
                self.lbl_api_status.configure(
                    text="接続テスト失敗 (キーが無効または通信エラー)", text_color="#c62828"
                )
            else:
                self._draw_api_status_dot("#f57f17")
                self.lbl_api_status.configure(
                    text="未検証 (「接続テスト」を行ってください)", text_color="#f57f17"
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
            if hasattr(self, "lbl_api_status") and self.lbl_api_status:
                self.lbl_api_status.configure(text="プロファイルなし", text_color="#757575")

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
        if env == "PRODUCTION":
            self.combo_env.set("本番環境 (Vertex AI 国内限定)")
            self.combo_region.configure(
                values=[
                    "asia-northeast1 (東京) [本番推奨・国内限定]",
                    "asia-northeast2 (大阪) [国内・現在Gemini未提供]",
                ],
                state="readonly",
            )
            reg = p.get("region", "asia-northeast1")
            if "asia-northeast2" in reg:
                self.combo_region.set("asia-northeast2 (大阪) [国内・現在Gemini未提供]")
            else:
                self.combo_region.set("asia-northeast1 (東京) [本番推奨・国内限定]")
        else:
            self.combo_env.set("テスト環境 (実験・プロンプト検証)")
            self.combo_region.configure(
                values=[
                    "asia-northeast1 (東京) [本番推奨・国内限定]",
                    "asia-northeast2 (大阪) [国内・現在Gemini未提供]",
                    "global (グローバル) [TEST専用・自動負荷分散]",
                ],
                state="normal",
            )
            reg = p.get("region", "")
            if "asia-northeast2" in reg:
                self.combo_region.set("asia-northeast2 (大阪) [国内・現在Gemini未提供]")
            elif "asia-northeast1" in reg:
                self.combo_region.set("asia-northeast1 (東京) [本番推奨・国内限定]")
            elif "global" in reg.lower():
                self.combo_region.set("global (グローバル) [TEST専用・自動負荷分散]")
            elif reg:
                self.combo_region.set(reg)
            else:
                self.combo_region.set("asia-northeast1 (東京) [本番推奨・国内限定]")

        prov = p.get("provider", "google_ai_studio" if env == "TEST" else "vertex_ai")
        if prov == "vertex_ai":
            self.combo_provider.set("Vertex AI")
        else:
            self.combo_provider.set("Google AI Studio")

        self._on_env_changed(self.combo_env.get(), reset_region=False)

        self.edit_model.delete(0, "end")
        self.edit_model.insert(0, p.get("model", ""))

        self.edit_project.delete(0, "end")
        self.edit_project.insert(0, p.get("project_id", ""))

        self.edit_apikey.delete(0, "end")
        ref = p.get("credential_ref")
        if ref and ref in self.pending_api_keys:
            self.edit_apikey.insert(0, self.pending_api_keys[ref])

        # フォーム各欄（project, apikey等）のロード後にステータス表示およびプレースホルダーを最新プロファイル内容に同期
        self._update_status_display_for_current()

        # CustomTkinter (v5.x) CTkEntryプレースホルダーの確実な再活性化 (課題B)
        # delete(0, "end") 実行時に内部状態 _is_focused=True が残っていると、Tkinter Entryが空でも
        # CTkEntry.delete() による _activate_placeholder() がスキップされ空白表示となる既知挙動への対策。
        # 公開API configure(placeholder_text=...) の呼び出し後、万一未活性状態であれば安全に _entry_focus_out() を呼び出して表示を確立する。
        if not (ref and ref in self.pending_api_keys):
            if hasattr(self.edit_apikey, "_placeholder_text_active") and not self.edit_apikey._placeholder_text_active:
                if hasattr(self.edit_apikey, "_entry_focus_out"):
                    try:
                        self.edit_apikey._entry_focus_out()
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

        if env == "PRODUCTION":
            prov = "vertex_ai"
            auth = "adc"
            reg = self._get_current_region_code()
            cred_ref = ""
            project_id = self.edit_project.get().strip()
        elif env == "TEST":
            prov = "vertex_ai" if self.combo_provider.get() == "Vertex AI" else "google_ai_studio"
            auth = "adc" if prov == "vertex_ai" else "api_key"
            reg = self._get_current_region_code() if prov == "vertex_ai" else ""
            cred_ref = old.get("credential_ref") or f"cred_{old.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
            project_id = self.edit_project.get().strip() if prov == "vertex_ai" else ""
        else:
            prov = old.get("provider", "")
            auth = old.get("auth_type", "")
            reg = old.get("region", "")
            cred_ref = old.get("credential_ref", "")
            project_id = old.get("project_id", "")

        model = self.edit_model.get().strip()
        if not model:
            if env in ("TEST", "PRODUCTION"):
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
            messagebox.showwarning("プロファイル未選択", "複製するプロファイルを選択してください。")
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
            if src_ref in self.pending_api_keys:
                self.pending_api_keys[new_cred_ref] = self.pending_api_keys[src_ref]
            else:
                try:
                    existing_key = keyring.get_password(get_keyring_service_name(), src_ref)
                    if existing_key:
                        self.pending_api_keys[new_cred_ref] = existing_key
                except Exception:
                    pass

        self.profiles.append(cloned)
        self._refresh_profile_list(selected_row=len(self.profiles) - 1)

    def delete_profile(self):
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("削除対象未選択", "削除するプロファイルを選択してください。")
            return
        p = self.profiles[idx]
        name = p.get("name", "")

        if not messagebox.askyesno(
            "削除確認",
            f"プロファイル「{name}」を削除しますか？\n（設定保存時に資格情報も破棄されます）",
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
        remaining_refs = {other_p.get("credential_ref") for other_p in self.profiles if other_p.get("credential_ref")}
        if ref and ref not in remaining_refs:
            self.pending_delete_credentials.add(ref)
            if ref in self.pending_api_keys:
                del self.pending_api_keys[ref]

        new_idx = min(idx, len(self.profiles) - 1) if self.profiles else None
        self._refresh_profile_list(selected_row=new_idx)

    def activate_profile(self):
        self._sync_form_into_current_profile()
        idx = self._get_selected_index()
        if idx is None or idx < 0 or idx >= len(self.profiles):
            messagebox.showwarning("接続先未選択", "使用する接続先プロファイルを選択してください。")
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

    def _invalidate_all_prod_profiles_to_unverified(self) -> bool:
        """ADC認証解除の成功に伴い、全PRODプロファイルの verified 状態を安全に unverified に失効させる。
        TESTプロファイルには一切影響を与えない。
        【ISSUE-A04】未保存のフォーム編集内容を永続化させないため、全プロファイル保存 (save_profiles(self.profiles)) は絶対に行わない。
        """
        # 1. メモリ上の全PRODプロファイルを unverified に更新
        for p in self.profiles:
            if not isinstance(p, dict):
                continue
            is_prod = (p.get("environment") == "PRODUCTION") or is_adc_profile(p)
            if is_prod:
                p["api_verification_status"] = "unverified"
                if "last_latency" in p:
                    del p["last_latency"]

        # 2. UI表示の更新
        cur_idx = getattr(self, "current_profile_index", None)
        if cur_idx is None:
            cur_idx = self._get_selected_index()

        # 画面に表示中のプロファイルがPRODまたはADCの場合、右ペイン詳細表示を更新
        if cur_idx is not None and 0 <= cur_idx < len(self.profiles):
            cur_p = self.profiles[cur_idx]
            if isinstance(cur_p, dict) and ((cur_p.get("environment") == "PRODUCTION") or is_adc_profile(cur_p)):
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
                saved_profiles = copy.deepcopy(self.profiles)

            if not isinstance(saved_profiles, list):
                return False

            updated_count = 0
            for disk_p in saved_profiles:
                if not isinstance(disk_p, dict):
                    continue
                is_prod = (disk_p.get("environment") == "PRODUCTION") or is_adc_profile(disk_p)
                if is_prod:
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
                        if isinstance(init_p, dict):
                            is_prod = (init_p.get("environment") == "PRODUCTION") or is_adc_profile(init_p)
                            if is_prod:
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

            try:
                self.after(0, self._on_adc_command_completed, action, exit_code, target_profile_id)
            except Exception:
                self._on_adc_command_completed(action, exit_code, target_profile_id)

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
            messagebox.showwarning("テスト対象未選択", "テストするプロファイルを選択してください。")
            return
        p = self.profiles[idx]

        prov = p.get("provider", "google_ai_studio")
        env = p.get("environment", "TEST")
        ref = p.get("credential_ref")

        # 入力事前検証
        entered_key = self.pending_api_keys.get(ref)
        if prov == "google_ai_studio":
            saved_key = None
            if not entered_key and ref:
                try:
                    saved_key = keyring.get_password(get_keyring_service_name(), ref)
                except Exception:
                    pass
            test_key = entered_key or saved_key
            if not test_key:
                messagebox.showerror(
                    "接続テストエラー",
                    "APIキーが設定されていません。APIキーを入力してからテストしてください。",
                )
                p["api_verification_status"] = "unset"
                self._update_status_display_for_current()
                return

        elif prov == "vertex_ai":
            if not p.get("project_id"):
                messagebox.showerror(
                    "接続テストエラー",
                    "Vertex AI では GCPプロジェクトID の入力が必須です。",
                )
                p["api_verification_status"] = "failed"
                self._update_status_display_for_current()
                return

        # UIのテスト中状態表示 (20秒タイムアウト管理)
        self._is_testing = True
        self._test_start_time = time.perf_counter()
        self._active_test_id = uuid.uuid4().hex
        current_test_id = self._active_test_id
        self.btn_conn_test.configure(state="disabled", text="テスト中...")
        self.lbl_api_status.configure(text="⏳ 接続テスト実行中...", text_color="#1565c0")
        self._log_diagnostic_event("CONN_TEST_START", p)

        def test_worker():
            result = None
            start_t = None
            try:
                start_t = time.perf_counter()
                test_profile = Profile(**p)
                # 20秒 (20000ms) の HTTP タイムアウトを指定
                if prov == "google_ai_studio" and entered_key:
                    client = AIClient(test_profile, api_key=entered_key, timeout_ms=20000)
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
                self.test_queue.put((result, p, idx, current_test_id))

        threading.Thread(target=test_worker, daemon=True).start()
        self._poll_test_queue()

    def _poll_test_queue(self):
        try:
            while True:
                item = self.test_queue.get_nowait()
                if len(item) == 4:
                    (result, p, idx, test_id) = item
                    if test_id != getattr(self, "_active_test_id", None):
                        self._log_diagnostic_event("CONN_TEST_LATE_RESPONSE_DROPPED", p, result=result)
                        continue
                else:
                    (result, p, idx) = item
                self._on_test_finished(result, p, idx)
        except queue.Empty:
            pass

        if self._is_testing:
            # 20秒セーフティ・タイムアウト判定 (UI層)
            if hasattr(self, "_test_start_time") and (time.perf_counter() - self._test_start_time > 20.0):
                self._handle_test_timeout()
                return
            self.test_after_id = self.after(50, self._poll_test_queue)

    def _handle_test_timeout(self):
        self._is_testing = False
        self._active_test_id = None
        self.btn_conn_test.configure(state="normal", text="接続テスト")

        idx = self._get_selected_index()
        if idx is not None and 0 <= idx < len(self.profiles):
            p = self.profiles[idx]
            p["api_verification_status"] = "failed"
            if "last_latency" in p:
                del p["last_latency"]
            self._refresh_profile_list(selected_row=idx)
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

    def _on_test_finished(self, result: dict, profile_dict: dict, profile_idx: int):
        self._is_testing = False
        self._active_test_id = None
        self.btn_conn_test.configure(state="normal", text="接続テスト")

        if result and result.get("success"):
            profile_dict["api_verification_status"] = "verified"
            elapsed_sec = result.get("elapsed", 0.0)
            elapsed_str = f"{elapsed_sec:.2f}秒"
            profile_dict["last_latency"] = elapsed_str

            has_match_info = "model_match_status" in result or "actual_model" in result
            actual_model = result.get("actual_model")
            match_status = result.get("model_match_status")
            if has_match_info:
                if not match_status:
                    match_status = "match" if actual_model else "unconfirmed"
                profile_dict["last_actual_model"] = actual_model or "実処理モデル未確認"
                profile_dict["model_match_status"] = match_status
            else:
                profile_dict["last_actual_model"] = ""
                profile_dict["model_match_status"] = ""

            self._refresh_profile_list(selected_row=profile_idx)

            env_disp = "本番環境" if profile_dict.get("environment") == "PRODUCTION" else "テスト環境"
            prov_disp = "Vertex AI" if profile_dict.get("provider") == "vertex_ai" else "Google AI Studio"
            model_disp = profile_dict.get("model", "")
            elapsed_ms = int(elapsed_sec * 1000)
            elapsed_disp = f"{elapsed_ms}ms"

            self._log_diagnostic_event("CONN_TEST_SUCCESS", profile_dict, result=result)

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
            profile_dict["api_verification_status"] = "failed"
            profile_dict["last_actual_model"] = ""
            profile_dict["model_match_status"] = ""
            if "last_latency" in profile_dict:
                del profile_dict["last_latency"]
            self._refresh_profile_list(selected_row=profile_idx)
            self._log_diagnostic_event("CONN_TEST_FAIL", profile_dict, result=result)
            err_msg = result.get("message", "接続エラー") if result else "不明なエラー"
            err_det = mask_sensitive_text(result.get("detail", "") if result else "")
            if (
                profile_dict.get("provider") == "vertex_ai"
                and result
                and result.get("status_code") == 401
                and "再認証" not in err_det
            ):
                err_det = (
                    f"{err_det}\n\n{format_adc_reauth_guidance('test')}"
                    if err_det
                    else format_adc_reauth_guidance("test")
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

        # (2) PRODリージョン国内制限等の厳格検証
        for p in self.profiles:
            if p.get("environment") == "PRODUCTION":
                reg = p.get("region")
                if reg not in ("asia-northeast1", "asia-northeast2"):
                    raise ValueError(
                        f"本番環境(PRODUCTION)のRegionは国内(東京/大阪)のみ許可されています。\n指定値: {reg}"
                    )

        # 1. APIキー変更時のKeyring credential_ref 再割り当て & ロールバック準備
        # 既存プロファイルのcredential_refに紐づくKeyringパスワードを上書きすると、
        # 後続のprofiles.dat保存が失敗した場合に旧認証情報が喪失するリスクがある。
        # そのため、APIキーが変更された既存プロファイルには新しい credential_ref を採番し、
        # 保存成功後にのみ旧 credential_ref を削除キューへ投入する。
        initial_refs = set()
        if hasattr(self, "initial_profiles_json") and self.initial_profiles_json:
            try:
                init_profiles = json.loads(self.initial_profiles_json)
                initial_refs = {ip.get("credential_ref") for ip in init_profiles if ip.get("credential_ref")}
            except Exception:
                pass

        ref_reassignments = []  # List of tuples: (profile_dict, old_ref, new_ref)
        registered_new_refs = []  # List of newly registered refs in Keyring for rollback

        # pending_api_keys に入っているキーの登録準備
        keys_to_register = []  # List of tuples: (target_ref, key_val)
        for p in self.profiles:
            old_ref = p.get("credential_ref")
            if old_ref and old_ref in self.pending_api_keys:
                key_val = self.pending_api_keys[old_ref]
                if key_val:
                    if old_ref in initial_refs:
                        # 既存プロファイルのKeyring上書きを回避するため新refを採番
                        new_ref = f"cred_{p.get('id', uuid.uuid4().hex[:8])}_{uuid.uuid4().hex[:4]}"
                        ref_reassignments.append((p, old_ref, new_ref))
                        keys_to_register.append((new_ref, key_val))
                    else:
                        keys_to_register.append((old_ref, key_val))

        # 新規作成等で直接 pending_api_keys に登録されているが上記ループで拾われなかったもの
        assigned_targets = {target_ref for target_ref, _ in keys_to_register}
        assigned_old_refs = {item[1] for item in ref_reassignments}
        for p in self.profiles:
            c_ref = p.get("credential_ref")
            if c_ref and c_ref in self.pending_api_keys and c_ref not in assigned_targets and c_ref not in assigned_old_refs:
                k_val = self.pending_api_keys[c_ref]
                if k_val:
                    keys_to_register.append((c_ref, k_val))

        # 2. Keyring への登録と profiles.dat 保存（失敗時はロールバック）
        try:
            # プロファイル dict の ref を新しい ref に更新
            for p, old_ref, new_ref in ref_reassignments:
                p["credential_ref"] = new_ref

            # Keyring へ登録
            for ref, key in keys_to_register:
                keyring.set_password(get_keyring_service_name(), ref, key)
                registered_new_refs.append(ref)

            # profiles.dat の安全な永続化
            if self.config_manager:
                self.config_manager.save_profiles(self.profiles)

        except Exception as e:
            # ロールバック: 新規登録したKeyringを削除し、プロファイルのrefを復元
            logger = getattr(self, "logger", None) or setup_logger()
            for r_ref in registered_new_refs:
                try:
                    keyring.delete_password(get_keyring_service_name(), r_ref)
                except Exception as rb_err:
                    logger.warning(f"ロールバック中のKeyring削除失敗 (ref={r_ref}): {rb_err}")

            for p, old_ref, new_ref in ref_reassignments:
                p["credential_ref"] = old_ref

            raise e

        # 3. profiles.dat 保存成功後のクリーンアップ:
        # (1) 再割り当てされた旧 credential_ref を削除キューに追加
        remaining_refs = {p.get("credential_ref") for p in self.profiles if p.get("credential_ref")}
        for _, old_ref, _ in ref_reassignments:
            if old_ref and old_ref not in remaining_refs:
                self.pending_delete_credentials.add(old_ref)

        # (2) keyring 削除キューの適用 (残存プロファイルで参照中の ref は保護)
        logger = getattr(self, "logger", None) or setup_logger()
        for ref in list(self.pending_delete_credentials):
            if ref not in remaining_refs:
                try:
                    keyring.delete_password(get_keyring_service_name(), ref)
                except Exception as del_err:
                    logger.warning(f"Keyring credential deletion warning for ref {ref}: {del_err}")
        self.pending_delete_credentials.clear()
        self.pending_api_keys.clear()

        self.initial_profiles_json = json.dumps(self.profiles, sort_keys=True)

        # 4. アクティブプロファイル変更通知 (0件または非アクティブ時は None を通知)
        if self.on_profile_activated:
            active_p = next((p for p in self.profiles if p.get("is_active")), None)
            self.on_profile_activated(active_p)

    def save_settings_in_place(self):
        """ダイアログを閉じずに現在の設定を保存"""
        try:
            row = self._get_selected_index()
            self._commit_storage()
            self._refresh_profile_list(selected_row=row)
            messagebox.showinfo(
                "保存完了",
                "接続プロファイルの設定を保存しました。そのままテストや編集を継続できます。",
            )
        except Exception as e:
            messagebox.showerror("保存エラー", f"設定の保存中にエラーが発生しました:\n{e}")

    def save_and_close(self):
        """設定を保存してダイアログを閉じる"""
        try:
            self._commit_storage()
            self.grab_release()
            self.destroy()
        except Exception as e:
            messagebox.showerror("保存エラー", f"設定の保存中にエラーが発生しました:\n{e}")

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
            ):
                return

        self.grab_release()
        self.destroy()
