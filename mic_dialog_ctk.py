"""
MeSA (Medical SOAP Assistant) - CustomTkinter マイク設定・動作テスト画面
旧版 (v1.0.1-beta) の「🎙️ マイク設定・動作テスト」画面のレイアウト・配色・操作性を忠実に再現。
完全寛容型ライセンス (非LGPL / Python 3.14) に準拠。

【主要機能】
1. 利用可能な入力デバイスの一覧表示:
   - システム既定のマイク (先頭選択肢)
   - デバイス名、ホストAPI (MME/DirectSound/WASAPI等)、ステータスアイコン (🟢/🔴/⚪)
2. デバイス識別と永続化:
   - デバイス番号だけでなくデバイス名とホストAPIの組み合わせで照合
   - 保存済みデバイスが見つからない場合の警告表示
3. 5秒テスト録音・VUメーター入力確認:
   - 非ブロッキングタイマーによる秒数カウントダウン
   - リアルタイム入力レベル表示
4. テスト音声再生・確認:
   - 録音直後のテスト音声試聴
   - ユーザー確認による「動作確認済み」「失敗」の明示的記録
5. 録音への反映:
   - 設定保存時にメイン画面へ通知、実際の録音処理で即時反映
"""

import os
import wave
import datetime
import threading
import uuid
import tkinter as tk
import ctk_messagebox as messagebox
import customtkinter as ctk
import numpy as np
import sounddevice as sd

from config_manager import ConfigManager
from audio_recorder import AudioRecorder, DeviceUnavailableError
from app_paths import get_app_temp_dir, get_app_icon_path
from encrypted_audio_container import secure_zero_bytearray
from typing import Optional, Set, Tuple, List
from app_logger import setup_logger, get_safe_error_summary, PrivacySanitizingFilter
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"
MAX_ERROR_DETAIL_LEN = 200


def app_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    """Windows 標準の ClearType 日本語フォント (Yu Gothic UI) を明示適用"""
    return ctk.CTkFont(family=DEFAULT_JP_FONT, size=size, weight=weight)


def filter_test_history_against_devices(test_history: list, available_devices: set) -> tuple[list, bool]:
    """
    現在接続されているデバイス (name, hostapi) のセットと test_history を照合し、
    接続されていないデバイスの履歴を除去した新しいリストと、変更があったかのフラグを返す。
    件数上限は設けず、未接続のデバイスのみを削除する。
    """
    if not isinstance(test_history, list):
        return [], False

    filtered = []
    changed = False
    for item in test_history:
        if not isinstance(item, dict):
            changed = True
            continue
        name = item.get("name")
        hostapi = item.get("hostapi")
        if (name, hostapi) in available_devices:
            filtered.append(item)
        else:
            changed = True

    return filtered, changed


class MicrophoneSettingsDialog(ctk.CTkToplevel):
    def __init__(self, parent=None, config_manager=None, on_settings_changed=None):
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager or ConfigManager()
        self.on_settings_changed = on_settings_changed
        self.logger = setup_logger()

        self.title("🎤 マイク設定・動作テスト")
        self.geometry("620x365")
        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_WINDOW)

        # アプリアイコン (.ico) の設定
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        if parent:
            self.transient(parent)
        self.grab_set()

        # 設定読み込み
        self.app_settings = self.config_manager.load_app_settings()
        self.test_history = list(self.app_settings.get("test_history", []))
        self.saved_mic = self.app_settings.get("input_device")
        self.saved_api = self.app_settings.get("input_hostapi")
        self.initial_saved_mic = self.saved_mic
        self.initial_saved_api = self.saved_api

        # テスト用リソース（新規テスト録音は完全オンメモリ・一時ファイル生成ゼロ）
        self.temp_dir = str(get_app_temp_dir())
        os.makedirs(self.temp_dir, exist_ok=True)
        self.test_audio_path = None
        self._test_pcm_buffer = None
        self._test_sample_rate = 16000
        self._test_channels = 1
        self.test_recorder = AudioRecorder(
            output_dir=None,
            sample_rate=16000,
            channels=1,
            in_memory=True,
            max_in_memory_bytes=16000 * 2 * 10,  # 5秒テスト用（最大10秒相当 320KB 上限）
        )

        # 状態管理
        self.is_test_recording = False
        self.is_playing = False
        self.test_countdown = 0
        self.countdown_after_id = None
        self.vu_after_id = None
        self.playback_after_id = None
        self.device_poll_after_id = None
        self._is_closing = False

        # クリーンアップ (前回のテスト音声)
        self._cleanup_temp_files()

        # デバイス一覧取得
        self.device_items = []
        self._cleanup_history_on_open_done = False
        self._enumerate_devices()

        # UI構築
        self._create_widgets()

        # デバイス動的検出ポーリング開始
        self._schedule_device_poll()

        # 初期選択状態の記録
        self.initial_selection_index = self.combo_mic_var.get()

        # 閉じるボタンのインターセプト
        self.protocol("WM_DELETE_WINDOW", self.on_close_requested)

    # ------------------------------------------------------------------
    # デバイス列挙
    # ------------------------------------------------------------------
    def _is_active_mic(self, item: dict) -> bool:
        """指定したアイテムが現在録音用として設定されているアクティブマイクか判定"""
        name = item.get("name")
        api = item.get("hostapi")
        if not self.saved_mic and not name:
            return True
        if self.saved_mic and name == self.saved_mic:
            if self.saved_api and api:
                return self.saved_api == api
            return True
        return False

    def _format_item_label(self, item: dict) -> str:
        """マイクアイテムの表示ラベル生成 (アクティブマイクには★を付与)"""
        star = "★ " if self._is_active_mic(item) else ""
        if not item.get("name"):
            return f"{star}(既定のマイク)"
        if item.get("status") == "missing":
            return f"⚠️ [未接続] {star}{item['name']} [{item.get('hostapi') or '不明'}]"
        status_tag = item.get("status_tag", "[未テスト]")
        return f"{status_tag} {star}{item['name']} [{item.get('hostapi', '')}]"

    def cleanup_stale_test_history(self, available_pairs: Optional[Set[Tuple[str, str]]] = None) -> bool:
        """
        現在認識されている入力デバイスと照合し、未接続デバイスのテスト履歴を整理。
        変更があった場合のみ設定ファイルを1回保存する。
        """
        if available_pairs is None:
            if not getattr(self, "_last_enumeration_success", False):
                return False
            available_pairs = getattr(self, "_available_pairs", set())

        filtered_history, changed = filter_test_history_against_devices(self.test_history, available_pairs)
        if changed:
            self.test_history = filtered_history
            try:
                cur_settings = self.config_manager.load_app_settings()
                cur_settings["test_history"] = self.test_history
                self.config_manager.save_app_settings(cur_settings)
            except Exception as e:
                self.logger.warning(f"Failed to save cleaned test_history: {get_safe_error_summary(e)}")
        return changed

    def _enumerate_devices(self):
        """利用可能な録音デバイスを列挙。エラー時はクラッシュせず安全にフォールバック"""
        self.device_items = []

        # 0番目: 既定のマイク
        self.device_items.append({
            "name": None,
            "hostapi": None,
            "label": "(既定のマイク)",
            "channels": 0,
            "status": "default",
            "tag": "[既定]",
        })

        try:
            # USB機器の挿抜を最新状態で反映するためPortAudioキャッシュを安全に再初期化
            sd._terminate()
            sd._initialize()
        except Exception:
            pass

        enumeration_success = False
        try:
            devices = sd.query_devices()
            apis = sd.query_hostapis()
            enumeration_success = True
        except Exception as e:
            self.logger.warning(f"Failed to query sound devices: {get_safe_error_summary(e)}")
            devices = []
            apis = []
            enumeration_success = False

        self._last_enumeration_success = enumeration_success

        available_pairs = set()
        if enumeration_success:
            for d in devices:
                if d.get("max_input_channels", 0) > 0:
                    name = d.get("name", "")
                    hostapi_idx = d.get("hostapi", 0)
                    hostapi_name = apis[hostapi_idx]["name"] if hostapi_idx < len(apis) else ""
                    available_pairs.add((name, hostapi_name))
        self._available_pairs = available_pairs

        # ダイアログ起動時の1回のみ、未接続デバイスのテスト履歴を整理
        if not getattr(self, "_cleanup_history_on_open_done", False) and enumeration_success:
            self._cleanup_history_on_open_done = True
            self.cleanup_stale_test_history(available_pairs)

        found_saved = False
        for d in devices:
            if d.get("max_input_channels", 0) > 0:
                name = d.get("name", "")
                hostapi_idx = d.get("hostapi", 0)
                hostapi_name = apis[hostapi_idx]["name"] if hostapi_idx < len(apis) else ""

                # テスト履歴から状態を取得 (明瞭な角括弧テキストタグ)
                status_tag = "[未テスト]"
                status_key = "unverified"
                for h in self.test_history:
                    if h.get("name") == name and h.get("hostapi") == hostapi_name:
                        if h.get("status") == "verified":
                            status_tag = "[確認済]"
                            status_key = "verified"
                        elif h.get("status") == "failed":
                            status_tag = "[要確認]"
                            status_key = "failed"
                        break

                item = {
                    "name": name,
                    "hostapi": hostapi_name,
                    "label": "",
                    "channels": d.get("max_input_channels", 1),
                    "status_tag": status_tag,
                    "status_key": status_key,
                }
                self.device_items.append(item)

                if self.saved_mic and name == self.saved_mic:
                    if self.saved_api and hostapi_name == self.saved_api:
                        found_saved = True
                    elif not found_saved:
                        found_saved = True

        # 保存されていたマイクが存在しない場合、警告用アイテムを追加して選択状態を保持
        self.saved_device_missing = False
        if self.saved_mic and not found_saved:
            self.saved_device_missing = True
            self.device_items.append({
                "name": self.saved_mic,
                "hostapi": self.saved_api,
                "label": "",
                "channels": 0,
                "status": "missing",
                "status_tag": "[未接続]",
                "status_key": "missing",
            })

        # 各アイテムのラベルに★とステータスタグを反映
        for item in self.device_items:
            item["label"] = self._format_item_label(item)

    # ------------------------------------------------------------------
    # UI 構築
    # ------------------------------------------------------------------
    def _create_widgets(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=16, pady=10)

        # 1. 説明ラベル (+2pt: 12pt -> 14pt)
        info_label = ctk.CTkLabel(
            container,
            text="使用するマイクを選択し、「5秒テスト録音開始」で音声入力が正常に行われるか確認してください。",
            font=app_font(size=13),
            text_color=ui_theme.TEXT_SECONDARY,
            wraplength=560,
            justify="left",
            anchor="w",
        )
        info_label.pack(fill="x", pady=(0, 6))

        # 2. マイク選択部
        mic_select_frame = ctk.CTkFrame(container, fg_color="transparent")
        mic_select_frame.pack(fill="x", pady=(0, 6))

        ctk.CTkLabel(
            mic_select_frame,
            text="録音マイク:",
            font=app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            width=76,
            anchor="w",
        ).pack(side="left", padx=(0, 6))

        labels = [item["label"] for item in self.device_items]
        self.combo_mic_var = tk.StringVar()

        # 初期選択ラベルの解決 (アクティブマイクを優先選択)
        initial_label = labels[0]
        for item in self.device_items:
            if self._is_active_mic(item):
                initial_label = item["label"]
                self._current_item = item
                break
        self.combo_mic_var.set(initial_label)

        self.combo_mic = ctk.CTkOptionMenu(
            mic_select_frame,
            values=labels,
            variable=self.combo_mic_var,
            font=app_font(size=13),
            dropdown_font=app_font(size=13),
            fg_color=ui_theme.BG_INPUT,
            button_color=ui_theme.BORDER_SOFT,
            button_hover_color=ui_theme.ENV_UNSET_BANNER_BORDER,
            text_color=ui_theme.TEXT_PRIMARY,
            dropdown_text_color=ui_theme.TEXT_PRIMARY,
            dropdown_fg_color=ui_theme.BG_INPUT,
            dropdown_hover_color=ui_theme.BG_HOVER_SOFT,
            command=self._on_mic_selection_changed,
            height=32,
        )
        self.combo_mic.pack(side="left", fill="x", expand=True)

        self.btn_refresh_devices = ctk.CTkButton(
            mic_select_frame,
            text="再検出",
            font=app_font(size=12),
            fg_color=ui_theme.BG_SURFACE,
            hover_color=ui_theme.BG_HOVER_SOFT,
            text_color=ui_theme.TEXT_SUBTITLE,
            border_color=ui_theme.BORDER_SOFT,
            border_width=1,
            width=58,
            height=32,
            corner_radius=4,
            command=self.refresh_devices_manually,
        )
        self.btn_refresh_devices.pack(side="right", padx=(6, 0))

        # ドロップダウンアイテムごとの色分け設定 & ドロップダウン展開フック
        self._apply_menu_item_colors()
        self._hook_dropdown_open()

        # 3. テストボックス (薄いグレー背景・枠線・角丸)
        self.test_box = ctk.CTkFrame(
            container,
            corner_radius=6,
            border_width=1,
            border_color=ui_theme.BORDER_SOFT,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
        )
        self.test_box.pack(fill="x", expand=False, pady=(0, 8), padx=0)

        test_inner = ctk.CTkFrame(self.test_box, fg_color="transparent")
        test_inner.pack(fill="both", expand=True, padx=12, pady=8)

        # ステータス表示行 (14px ベクター円 + テキスト)
        status_line = ctk.CTkFrame(test_inner, fg_color="transparent")
        status_line.pack(fill="x", pady=(0, 6))

        self.lbl_mic_status_prefix = ctk.CTkLabel(
            status_line,
            text="ステータス: ",
            font=app_font(size=14, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_mic_status_prefix.pack(side="left", padx=(0, 4))

        self.box_status_canvas = tk.Canvas(
            status_line,
            width=18,
            height=18,
            highlightthickness=0,
            bd=0,
            bg=ui_theme.resolve_color(ui_theme.BG_SURFACE_SUBTLE),
        )
        self.box_status_canvas.pack(side="left", padx=(0, 6))

        self.lbl_mic_status = ctk.CTkLabel(
            status_line,
            text="",
            font=app_font(size=13, weight="bold"),
            anchor="w",
            justify="left",
        )
        self.lbl_mic_status.pack(side="left", fill="x", expand=True)

        # マイク入力レベルバー
        vol_frame = ctk.CTkFrame(test_inner, fg_color="transparent")
        vol_frame.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(
            vol_frame,
            text="マイク入力:",
            font=app_font(size=13),
            text_color=ui_theme.TEXT_LABEL_DIM,
            width=70,
            anchor="w",
        ).pack(side="left", padx=(0, 6))

        self.test_volume_bar = ctk.CTkProgressBar(
            vol_frame,
            height=16,
            fg_color=ui_theme.BG_TRACK_MUTED,
            progress_color=ui_theme.VOL_MIC_TEST,
            border_color=ui_theme.BORDER_SOFT,
            border_width=1,
            corner_radius=3,
        )
        self.test_volume_bar.pack(side="left", fill="x", expand=True)
        self.test_volume_bar.set(0.0)

        # テストボタン行
        btn_row = ctk.CTkFrame(test_inner, fg_color="transparent")
        btn_row.pack(fill="x", pady=(0, 6))

        self.btn_start_test = ctk.CTkButton(
            btn_row,
            text="● 5秒テスト録音開始",
            font=app_font(size=13, weight="bold"),
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            width=176,
            height=32,
            corner_radius=4,
            command=self.start_mic_test,
        )
        self.btn_start_test.pack(side="left", fill="x", expand=True, padx=(0, 4))

        self.btn_play_test = ctk.CTkButton(
            btn_row,
            text="▶ テスト音声を聴く",
            font=app_font(size=13),
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            width=176,
            height=32,
            corner_radius=4,
            state="disabled",
            command=self.play_test_audio,
        )
        self.btn_play_test.pack(side="left", fill="x", expand=True, padx=4)

        self.btn_stop_test = ctk.CTkButton(
            btn_row,
            text="■ 停止",
            font=app_font(size=13),
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            width=176,
            height=32,
            corner_radius=4,
            state="disabled",
            command=self.stop_test_audio,
        )
        self.btn_stop_test.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # 2段目: 動作確認判定ボタン行 (2ボタン: 確認OK / 聞こえない)
        verify_row = ctk.CTkFrame(test_inner, fg_color="transparent")
        verify_row.pack(fill="x", pady=(0, 4))

        self.btn_mark_verified = ctk.CTkButton(
            verify_row,
            text="✔ 音声確認OK",
            font=app_font(size=12, weight="bold"),
            fg_color=ui_theme.BG_SURFACE,
            hover_color=ui_theme.TINT_GREEN_BG,
            text_color=ui_theme.TINT_GREEN_TEXT,
            border_color=ui_theme.TINT_GREEN_BORDER,
            border_width=1,
            width=268,
            height=32,
            corner_radius=4,
            state="disabled",
            command=self.mark_mic_verified,
        )
        self.btn_mark_verified.pack(side="left", fill="x", expand=True, padx=(0, 4))

        self.btn_mark_failed = ctk.CTkButton(
            verify_row,
            text="✖ 聞こえない",
            font=app_font(size=12),
            fg_color=ui_theme.TINT_RED_BG,
            hover_color=ui_theme.TINT_RED_HOVER,
            text_color=ui_theme.TINT_RED_TEXT,
            border_color=ui_theme.TINT_RED_BORDER,
            border_width=1,
            width=268,
            height=32,
            corner_radius=4,
            state="disabled",
            command=self.mark_mic_failed,
        )
        self.btn_mark_failed.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # 3段目: 録音マイク指定ボタン行 (1ボタン: 幅固定で選択マイク/既定マイクを録音で使用)
        active_row = ctk.CTkFrame(test_inner, fg_color="transparent")
        active_row.pack(fill="x", pady=(0, 2))

        self.btn_set_active = ctk.CTkButton(
            active_row,
            text="★ このマイクを録音で使用する",
            font=app_font(size=12, weight="bold"),
            fg_color=ui_theme.TINT_BLUE_BG,
            hover_color=ui_theme.TINT_BLUE_HOVER,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.TINT_BLUE_BORDER,
            border_width=1,
            width=540,
            height=34,
            corner_radius=4,
            command=self.set_as_active_mic,
        )
        self.btn_set_active.pack(fill="x", expand=True)

        # 4. フッターボタン行
        footer = ctk.CTkFrame(container, fg_color="transparent")
        footer.pack(fill="x", side="bottom", pady=(2, 0))

        self.btn_save_keep = ctk.CTkButton(
            footer,
            text="💾 設定を保存",
            font=app_font(size=13, weight="bold"),
            fg_color=ui_theme.BTN_SAVE_GREEN_BG,
            hover_color=ui_theme.BTN_SAVE_GREEN_HOVER,
            text_color=ui_theme.BTN_SUCCESS_TEXT,
            border_color=ui_theme.BTN_SUCCESS_BORDER,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.save_settings_in_place,
        )
        self.btn_save_keep.pack(side="left")

        self.btn_save_close = ctk.CTkButton(
            footer,
            text="設定を保存して閉じる",
            font=app_font(size=13, weight="bold"),
            fg_color=ui_theme.BTN_PRIMARY_BG,
            hover_color=ui_theme.BTN_PRIMARY_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.save_and_close,
        )
        self.btn_save_close.pack(side="right", padx=(8, 0))

        self.btn_cancel = ctk.CTkButton(
            footer,
            text="保存せずに閉じる",
            font=app_font(size=13),
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.cancel_and_close,
        )
        self.btn_cancel.pack(side="right")

        # ステータス表示の初回更新
        self._update_mic_status_label()

    # ------------------------------------------------------------------
    # 選択イベントとステータス表示
    # ------------------------------------------------------------------
    def _hook_dropdown_open(self):
        """ドロップダウンメニューが開かれる直前にアイテム色分けを確実に再適用"""
        if hasattr(self, "combo_mic") and hasattr(self.combo_mic, "_open_dropdown_menu"):
            orig_open = self.combo_mic._open_dropdown_menu

            def _wrapped_open():
                self._apply_menu_item_colors()
                orig_open()

            self.combo_mic._open_dropdown_menu = _wrapped_open

    def _get_current_selected_item(self):
        label = self.combo_mic_var.get()
        for item in self.device_items:
            if item["label"] == label:
                self._current_item = item
                return item
        if hasattr(self, "_current_item") and self._current_item in self.device_items:
            return self._current_item
        return self.device_items[0] if self.device_items else None

    def _on_mic_selection_changed(self, choice=None):
        """マイク変更時は即座に過去のテスト音声と再生状態を完全クリーンアップ"""
        self.stop_test_audio()
        self._cleanup_temp_files()
        cur_label = self.combo_mic_var.get()
        for item in self.device_items:
            if item["label"] == cur_label:
                self._current_item = item
                break
        self._update_mic_status_label()
        self.btn_play_test.configure(state="disabled")
        self.btn_stop_test.configure(state="disabled")
        self.btn_mark_verified.configure(state="disabled")
        self.btn_mark_failed.configure(state="disabled")

    def _on_reset_to_default_mic(self):
        if self.device_items:
            self.saved_mic = None
            self.saved_api = None
            for it in self.device_items:
                it["label"] = self._format_item_label(it)
            new_labels = [it["label"] for it in self.device_items]
            self.combo_mic.configure(values=new_labels)
            self._apply_menu_item_colors()
            self._current_item = self.device_items[0]
            self.combo_mic_var.set(self.device_items[0]["label"])
            self._on_mic_selection_changed()

    def refresh_devices_manually(self):
        """手動更新ボタン押下時のデバイス一覧再検出"""
        self._refresh_device_list_preserving_selection()

    def _refresh_device_list_preserving_selection(self):
        """現在の選択状態を維持しながらデバイス一覧を最新化"""
        prev_name = self._current_item.get("name") if hasattr(self, "_current_item") and self._current_item else None
        prev_api = self._current_item.get("hostapi") if hasattr(self, "_current_item") and self._current_item else None

        self._enumerate_devices()
        new_labels = [it["label"] for it in self.device_items]
        self.combo_mic.configure(values=new_labels)
        self._apply_menu_item_colors()

        matched_item = None
        if prev_name is not None:
            for it in self.device_items:
                if it.get("name") == prev_name and it.get("hostapi") == prev_api:
                    matched_item = it
                    break
        if not matched_item and self.device_items:
            matched_item = self.device_items[0]

        self._current_item = matched_item
        if matched_item:
            self.combo_mic_var.set(matched_item["label"])
        self._update_mic_status_label()

    def _is_alive(self) -> bool:
        try:
            return not getattr(self, "_is_closing", False) and bool(self.winfo_exists())
        except Exception:
            return False

    def _cancel_timer(self, attr_name: str):
        timer_id = getattr(self, attr_name, None)
        if timer_id:
            try:
                self.after_cancel(timer_id)
            except Exception:
                pass
            setattr(self, attr_name, None)

    def _schedule_device_poll(self):
        if self._is_alive():
            self.device_poll_after_id = self.after(2500, self._on_device_poll_tick)

    def _on_device_poll_tick(self):
        if not self._is_alive():
            return
        if not self.is_test_recording and not self.is_playing:
            try:
                sd._terminate()
                sd._initialize()
                cur_devs = sd.query_devices()
                apis = sd.query_hostapis()
                input_devs = [
                    (d.get("name"), apis[d.get("hostapi", 0)]["name"] if d.get("hostapi", 0) < len(apis) else "")
                    for d in cur_devs if d.get("max_input_channels", 0) > 0
                ]
                prev_devs = [
                    (it.get("name"), it.get("hostapi"))
                    for it in self.device_items if it.get("name") is not None
                ]
                if input_devs != prev_devs:
                    self._refresh_device_list_preserving_selection()
            except Exception:
                pass
        self._schedule_device_poll()

    def _apply_menu_item_colors(self):
        """ドロップダウンメニューのアイテムごとの文字色を設定 (確認済=緑, 未確認=黄, 失敗/未接続=赤, 既定=灰)"""
        if not hasattr(self, "combo_mic") or not hasattr(self.combo_mic, "_dropdown_menu"):
            return
        menu = self.combo_mic._dropdown_menu
        c_green = ui_theme.resolve_color(ui_theme.MIC_MENU_VERIFIED)
        c_yellow = ui_theme.resolve_color(ui_theme.MIC_MENU_UNVERIFIED)
        c_red = ui_theme.resolve_color(ui_theme.MIC_MENU_FAILED)
        c_gray = ui_theme.resolve_color(ui_theme.MIC_MENU_DEFAULT)

        for idx, item in enumerate(self.device_items):
            status = item.get("status_key", "default")
            if status == "verified":
                fg = c_green
            elif status == "failed" or status == "missing":
                fg = c_red
            elif status == "unverified":
                fg = c_yellow
            else:
                fg = c_gray
            try:
                menu.entryconfigure(idx, foreground=fg, activeforeground=fg)
            except Exception:
                pass

    def _draw_vector_circle(self, canvas: tk.Canvas, fill_color: str, bg_color: str):
        """14px ベクター円の描画 (18x18px キャンバス内、余白2pxで枠線・欠け防止)"""
        canvas.configure(bg=bg_color)
        canvas.delete("all")
        canvas.create_oval(
            2, 2, 16, 16,
            fill=fill_color,
            outline="",
            width=0,
        )

    def _update_mic_status_label(self):
        item = self._get_current_selected_item()
        # 色定義 (テーマ解決済み単色)
        c_green = ui_theme.resolve_color(ui_theme.DOT_GREEN)
        c_yellow = ui_theme.resolve_color(ui_theme.DOT_YELLOW)
        c_red = ui_theme.resolve_color(ui_theme.DOT_RED)
        c_gray = ui_theme.resolve_color(ui_theme.DOT_GRAY)

        box_bg = ui_theme.resolve_color(ui_theme.BG_SURFACE_SUBTLE)

        # 3段目ボタンの表示・状態更新 (録音マイク指定)
        is_default_active = (self.saved_mic is None)

        if hasattr(self, "btn_set_active"):
            if item and self._is_active_mic(item) and item.get("name") is not None:
                # 選択中の個別マイクが現在使用中の場合
                self.btn_set_active.configure(
                    text="★ このマイクで録音中",
                    fg_color=ui_theme.TINT_GREEN_BG,
                    hover_color=ui_theme.TINT_GREEN_HOVER,
                    text_color=ui_theme.TINT_GREEN_TEXT,
                    border_color=ui_theme.TINT_GREEN_BORDER,
                    border_width=1,
                    state="normal",
                )
            elif item and item.get("name") is None:
                # 既定のマイクが選択されている場合
                if is_default_active:
                    self.btn_set_active.configure(
                        text="★ 既定のマイクで録音中",
                        fg_color=ui_theme.TINT_GREEN_BG,
                        hover_color=ui_theme.TINT_GREEN_HOVER,
                        text_color=ui_theme.TINT_GREEN_TEXT,
                        border_color=ui_theme.TINT_GREEN_BORDER,
                        border_width=1,
                        state="normal",
                    )
                else:
                    self.btn_set_active.configure(
                        text="★ 既定のマイクを録音に使用する",
                        fg_color=ui_theme.TINT_BLUE_BG,
                        hover_color=ui_theme.TINT_BLUE_HOVER,
                        text_color=ui_theme.TINT_BLUE_TEXT,
                        border_color=ui_theme.TINT_BLUE_BORDER,
                        border_width=1,
                        state="normal",
                    )
            else:
                # 選択中のマイクが現在使用中ではない場合
                self.btn_set_active.configure(
                    text="★ このマイクを録音で使用する",
                    fg_color=ui_theme.TINT_BLUE_BG,
                    hover_color=ui_theme.TINT_BLUE_HOVER,
                    text_color=ui_theme.TINT_BLUE_TEXT,
                    border_color=ui_theme.TINT_BLUE_BORDER,
                    border_width=1,
                    state="normal",
                )

        if not item or not item.get("name"):
            self._draw_vector_circle(self.box_status_canvas, c_gray, box_bg)
            self.lbl_mic_status.configure(
                text="既定のマイク (システム規定の設定に従います)",
                text_color=ui_theme.TEXT_HINT,
            )
            return

        name = item.get("name")
        host_api = item.get("hostapi")

        if item.get("status") == "missing":
            self._draw_vector_circle(self.box_status_canvas, c_red, box_bg)
            self.lbl_mic_status.configure(
                text=f"接続エラー (未接続: 保存されたマイク '{name}' が検出されません)",
                text_color=ui_theme.TEXT_ERROR,
            )
            return

        status_text = "未テスト (このマイクで録音確認を行ってください)"
        status_color = ui_theme.TEXT_WARNING_AMBER
        circle_color = c_yellow

        for h in self.test_history:
            if h.get("name") == name and h.get("hostapi") == host_api:
                if h.get("status") == "verified":
                    t_str = h.get("last_tested", "")
                    status_text = f"動作確認済み ({t_str} テスト成功)"
                    status_color = ui_theme.TEXT_SUCCESS
                    circle_color = c_green
                elif h.get("status") == "failed":
                    t_str = h.get("last_tested", "")
                    detail = h.get("error_detail", "エラーのため失敗")
                    status_text = f"過去に失敗・要確認 ({t_str} {detail})"
                    status_color = ui_theme.TEXT_ERROR_DEEP
                    circle_color = c_red
                break

        self._draw_vector_circle(self.box_status_canvas, circle_color, box_bg)
        self.lbl_mic_status.configure(
            text=status_text,
            text_color=status_color,
        )

    # ------------------------------------------------------------------
    # テスト録音・再生・停止
    # ------------------------------------------------------------------
    def start_mic_test(self):
        """5秒間のテスト録音を開始"""
        if self.is_test_recording or self.is_playing:
            self.stop_test_audio()

        self._cleanup_temp_files()

        item = self._get_current_selected_item()
        target_name = item.get("name") if item else None
        target_api = item.get("hostapi") if item else None

        if item and item.get("status") == "missing":
            messagebox.showerror(
                "接続エラー",
                f"選択されたマイク '{target_name}' は現在Windowsに認識されていません。\n"
                "USB接続を確認するか、別のマイクを選択してください。",
                parent=self,
            )
            return

        try:
            self.test_recorder.start_recording(device_name=target_name, hostapi_name=target_api, env="TEST")
        except Exception as e:
            self.logger.warning(f"Mic test start failed: {get_safe_error_summary(e)}")
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("テスト録音エラー", f"マイクの初期化・開始に失敗しました:\n{safe_err}", parent=self)
            self._record_test_result(target_name, target_api, "failed", safe_err)
            return

        self.is_test_recording = True
        self.btn_start_test.configure(state="disabled")
        self.btn_play_test.configure(state="disabled")
        self.btn_stop_test.configure(state="normal")
        self.btn_mark_verified.configure(state="disabled")
        self.btn_mark_failed.configure(state="disabled")
        self.test_volume_bar.set(0.0)

        self.test_countdown = 5
        self.btn_start_test.configure(text=f"録音中... ({self.test_countdown}秒)")

        self._schedule_countdown_tick()
        self._schedule_vu_tick()

    def _schedule_countdown_tick(self):
        if self.is_test_recording and self._is_alive():
            self.countdown_after_id = self.after(1000, self._on_countdown_tick)

    def _on_countdown_tick(self):
        if not self._is_alive() or not self.is_test_recording:
            return
        self.test_countdown -= 1
        if self.test_countdown > 0:
            self.btn_start_test.configure(text=f"録音中... ({self.test_countdown}秒)")
            self._schedule_countdown_tick()
        else:
            self._finish_mic_test()

    def _schedule_vu_tick(self):
        if self.is_test_recording and self._is_alive():
            self.vu_after_id = self.after(50, self._on_vu_tick)

    def _on_vu_tick(self):
        if not self._is_alive():
            return
        if not self.is_test_recording:
            self.test_volume_bar.set(0.0)
            return

        vol = getattr(self.test_recorder, "current_volume", 0.0)
        # 0.0 ~ 1.0 にスケーリング
        scaled_vol = min(max(vol * 5.0, 0.0), 1.0)
        self.test_volume_bar.set(scaled_vol)
        self._schedule_vu_tick()

    def _clear_test_audio_buffer(self):
        """オンメモリ 5 秒テスト音声バッファをベストエフォートでゼロ埋め解放する。"""
        buf = getattr(self, "_test_pcm_buffer", None)
        if isinstance(buf, bytearray):
            secure_zero_bytearray(buf)
        self._test_pcm_buffer = None

    def _has_test_audio(self) -> bool:
        buf = getattr(self, "_test_pcm_buffer", None)
        if isinstance(buf, bytearray) and len(buf) > 0:
            return True
        path = getattr(self, "test_audio_path", None)
        return bool(path and os.path.exists(path))

    def _store_test_recording_result(self, res) -> bool:
        """オンメモリ録音結果を取り込み、再生・確認ボタンを有効化する。"""
        if not isinstance(res, dict):
            return False
        pcm_buf = res.get("pcm_buffer")
        if isinstance(pcm_buf, bytearray) and len(pcm_buf) > 0:
            self._clear_test_audio_buffer()
            self._test_pcm_buffer = pcm_buf
            self._test_sample_rate = int(res.get("sample_rate") or 16000)
            self._test_channels = int(res.get("channels") or 1)
            self.test_audio_path = None
            return True
        return False

    def _finish_mic_test(self):
        """5秒テスト録音の完了処理（完全オンメモリ・一時ファイル作成なし）"""
        self.is_test_recording = False
        if self.vu_after_id:
            try:
                self.after_cancel(self.vu_after_id)
            except Exception:
                pass
            self.vu_after_id = None
        self.test_volume_bar.set(0.0)

        res = None
        try:
            res = self.test_recorder.stop_recording()
        except Exception as e:
            self.logger.warning(f"Error stopping test recorder: {get_safe_error_summary(e)}")

        self.btn_start_test.configure(state="normal", text="● 5秒テスト録音開始")
        self.btn_stop_test.configure(state="disabled")

        if self._store_test_recording_result(res):
            self.btn_play_test.configure(state="normal")
            self.btn_mark_verified.configure(state="normal")
            self.btn_mark_failed.configure(state="normal")
            # メッセージボックスは出さず、ボタン有効化でユーザーに通知

    def play_test_audio(self):
        """テスト音声をオンメモリで再生"""
        pcm_buf = getattr(self, "_test_pcm_buffer", None)
        if isinstance(pcm_buf, bytearray) and len(pcm_buf) > 0:
            try:
                sr = int(getattr(self, "_test_sample_rate", 16000) or 16000)
                ch = int(getattr(self, "_test_channels", 1) or 1)
                audio_data = np.frombuffer(pcm_buf, dtype=np.int16).copy()
                if ch > 1:
                    audio_data = audio_data.reshape(-1, ch)
                if sr <= 0 or len(audio_data) == 0:
                    raise ValueError("テスト音声データが不正または空です。")

                self.is_playing = True
                sd.play(audio_data, samplerate=sr)

                self.btn_play_test.configure(state="disabled")
                self.btn_stop_test.configure(state="normal")

                duration_ms = int(len(audio_data) / sr * 1000) + 150
                self.playback_after_id = self.after(duration_ms, self._on_playback_finished)
                return
            except Exception as e:
                self.logger.warning(f"Test audio playback failed: {get_safe_error_summary(e)}")
                safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
                messagebox.showerror("再生エラー", f"テスト音声の再生に失敗しました:\n{safe_err}", parent=self)
                self._on_playback_finished()
                return

        if not self.test_audio_path or not os.path.exists(self.test_audio_path):
            messagebox.showwarning("再生エラー", "テスト音声データが見つかりません。\n再度テスト録音を行ってください。", parent=self)
            return

        try:
            with wave.open(self.test_audio_path, "rb") as wf:
                sr = wf.getframerate()
                ch = wf.getnchannels()
                frames = wf.readframes(wf.getnframes())
                audio_data = np.frombuffer(frames, dtype=np.int16)
                if ch > 1:
                    audio_data = audio_data.reshape(-1, ch)

            if sr <= 0 or len(audio_data) == 0:
                raise ValueError("テスト音声データが不正または空です。")

            self.is_playing = True
            sd.play(audio_data, samplerate=sr)

            self.btn_play_test.configure(state="disabled")
            self.btn_stop_test.configure(state="normal")

            # 再生終了タイマー
            duration_ms = int(len(audio_data) / sr * 1000) + 150
            self.playback_after_id = self.after(duration_ms, self._on_playback_finished)
        except Exception as e:
            self.logger.warning(f"Test audio playback failed: {get_safe_error_summary(e)}")
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("再生エラー", f"テスト音声の再生に失敗しました:\n{safe_err}", parent=self)
            self._on_playback_finished()

    def _on_playback_finished(self):
        self.is_playing = False
        if not self._is_alive():
            return
        has_audio = self._has_test_audio()
        self.btn_play_test.configure(state="normal" if has_audio else "disabled")
        self.btn_stop_test.configure(state="disabled")

    def stop_test_audio(self):
        """テスト録音中なら録音中断、再生中なら再生停止"""
        if self.is_test_recording:
            self.is_test_recording = False
            if self.countdown_after_id:
                try:
                    self.after_cancel(self.countdown_after_id)
                except Exception:
                    pass
                self.countdown_after_id = None
            if self.vu_after_id:
                try:
                    self.after_cancel(self.vu_after_id)
                except Exception:
                    pass
                self.vu_after_id = None

            res = None
            try:
                res = self.test_recorder.stop_recording()
            except Exception:
                pass

            self.btn_start_test.configure(state="normal", text="● 5秒テスト録音開始")
            self.btn_stop_test.configure(state="disabled")
            self.test_volume_bar.set(0.0)

            # 途中停止（3秒等）でも音声データがあればオンメモリ再生可能にする
            if self._store_test_recording_result(res):
                self.btn_play_test.configure(state="normal")
                self.btn_mark_verified.configure(state="normal")
                self.btn_mark_failed.configure(state="normal")

        if self.is_playing:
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
            has_audio = self._has_test_audio()
            self.btn_play_test.configure(state="normal" if has_audio else "disabled")
            self.btn_stop_test.configure(state="disabled")

    # ------------------------------------------------------------------
    # 動作確認の記録
    # ------------------------------------------------------------------
    def _record_test_result(self, mic_name, host_api, status, error_detail=""):
        if not mic_name:
            return
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        safe_detail = PrivacySanitizingFilter.sanitize_text(str(error_detail or "")).replace("\r", " ").replace("\n", " ").strip()
        if len(safe_detail) > MAX_ERROR_DETAIL_LEN:
            safe_detail = safe_detail[:MAX_ERROR_DETAIL_LEN] + "..."

        found = False
        for h in self.test_history:
            if h.get("name") == mic_name and h.get("hostapi") == host_api:
                h["status"] = status
                h["last_tested"] = now_str
                h["error_detail"] = safe_detail
                found = True
                break
        if not found:
            self.test_history.append({
                "name": mic_name,
                "hostapi": host_api,
                "status": status,
                "last_tested": now_str,
                "error_detail": safe_detail,
            })

        # 対象アイテムの状態とラベルを更新
        status_tag = "[確認済]" if status == "verified" else "[要確認]"
        for item in self.device_items:
            if item.get("name") == mic_name and item.get("hostapi") == host_api:
                item["status_tag"] = status_tag
                item["status_key"] = status
                item["label"] = self._format_item_label(item)
                self._current_item = item
                break

        # テスト履歴のみ保存 (録音用マイク設定は変更しない)
        try:
            cur_settings = self.config_manager.load_app_settings()
            cur_settings["test_history"] = self.test_history
            self.config_manager.save_app_settings(cur_settings)
        except Exception as e:
            self.logger.warning(f"Failed to save test_history on test stop: {get_safe_error_summary(e)}")

        new_labels = [it["label"] for it in self.device_items]
        self.combo_mic.configure(values=new_labels)
        self._apply_menu_item_colors()

        if hasattr(self, "_current_item") and self._current_item:
            self.combo_mic_var.set(self._current_item["label"])

        self._update_mic_status_label()

        # もしこのマイクがアクティブマイクなら、メイン画面インジケーター（円の色）も更新
        if hasattr(self, "_current_item") and self._is_active_mic(self._current_item):
            if self.on_settings_changed:
                self.on_settings_changed({
                    "input_device": self.saved_mic,
                    "input_hostapi": self.saved_api,
                    "test_history": self.test_history,
                })

    def mark_mic_verified(self):
        """音声を確認できた -> 動作確認済みとして記録 (メッセージボックスなし・録音マイク切替は行わない)"""
        item = self._get_current_selected_item()
        if item and item.get("name"):
            name = item.get("name")
            api = item.get("hostapi")
            self._record_test_result(name, api, "verified")

    def mark_mic_failed(self):
        """聞こえない／問題あり -> 失敗として記録 (メッセージボックスなし)"""
        item = self._get_current_selected_item()
        if item and item.get("name"):
            name = item.get("name")
            api = item.get("hostapi")
            self._record_test_result(name, api, "failed", "ユーザー確認で問題あり")

    def set_as_active_mic(self):
        """選択中のマイクを通常録音用マイクとして設定・即時保存し★を反映"""
        item = self._get_current_selected_item()
        if not item:
            return

        target_name = item.get("name")
        target_api = item.get("hostapi")

        if not target_name:
            self._on_reset_to_default_mic()
            return

        if item.get("status") == "missing":
            messagebox.showerror(
                "設定エラー",
                f"未接続のマイク '{target_name}' は通常録音用として設定できません。\n"
                "接続されているマイクを選択してください。",
                parent=self,
            )
            return

        # 失敗判定されたマイクの場合は警告確認
        if target_name:
            for h in self.test_history:
                if h.get("name") == target_name and h.get("hostapi") == target_api and h.get("status") == "failed":
                    if not messagebox.askyesno(
                        "失敗マイクの選択",
                        f"選択されているマイク '{target_name}' は、動作確認テストで「要確認・失敗」と記録されています。\n\n"
                        "本当にこのマイクを設定しますか？",
                        parent=self,
                    ):
                        return
                    break

        self.saved_mic = target_name
        self.saved_api = target_api

        # 全アイテムのラベルを再生成（★を新アクティブマイクに移動）
        for it in self.device_items:
            it["label"] = self._format_item_label(it)

        new_labels = [it["label"] for it in self.device_items]
        self.combo_mic.configure(values=new_labels)
        self._apply_menu_item_colors()

        self._current_item = item
        self.combo_mic_var.set(item["label"])
        self.initial_selection_index = item["label"]

        self._update_mic_status_label()

    # ------------------------------------------------------------------
    # 保存と終了
    # ------------------------------------------------------------------
    def _save_mic_settings_to_storage(self) -> bool:
        target_name = self.saved_mic
        target_api = self.saved_api

        try:
            self.config_manager.save_mic_settings(target_name, target_api, self.test_history)
        except Exception as e:
            self.logger.error(f"Failed to save mic settings: {get_safe_error_summary(e)}")
            try:
                messagebox.showerror(
                    "保存エラー",
                    "マイク設定を保存できませんでした。設定ファイルの保存先やアクセス権を確認し、もう一度お試しください。",
                    parent=self,
                )
            except Exception:
                pass
            return False

        self.initial_saved_mic = target_name
        self.initial_saved_api = target_api
        self.initial_selection_index = self.combo_mic_var.get()

        if self.on_settings_changed:
            self.on_settings_changed({
                "input_device": target_name,
                "input_hostapi": target_api,
                "test_history": self.test_history,
            })
        return True

    def is_dirty(self) -> bool:
        """未保存の録音マイク変更が存在するか判定"""
        return (self.saved_mic != self.initial_saved_mic) or (self.saved_api != self.initial_saved_api)

    def save_settings_in_place(self):
        if self._save_mic_settings_to_storage():
            messagebox.showinfo("保存完了", "マイク設定を保存しました。そのままテストを継続できます。", parent=self)

    def _finalize_and_close(self):
        """全タイマー停止・録音/再生中断・グラブ解放・一時ファイル削除を安全に実行して閉じる"""
        self._is_closing = True
        self._cancel_timer("device_poll_after_id")
        self._cancel_timer("countdown_after_id")
        self._cancel_timer("vu_after_id")
        self._cancel_timer("playback_after_id")

        if self.is_test_recording:
            self.is_test_recording = False
            try:
                self.test_recorder.cancel_recording()
            except Exception as e:
                self.logger.warning(f"Failed to cancel test recording on close: {get_safe_error_summary(e)}")

        if self.is_playing:
            self.is_playing = False
            try:
                sd.stop()
            except Exception:
                pass

        try:
            self.grab_release()
        except Exception:
            pass

        self._clear_test_audio_buffer()
        self._cleanup_temp_files()
        self.destroy()

    def destroy(self):
        if getattr(self, "is_playing", False):
            self.is_playing = False
            try:
                sd.stop()
            except Exception:
                pass
        self._clear_test_audio_buffer()
        super().destroy()

    def save_and_close(self):
        if not self._save_mic_settings_to_storage():
            return
        self._finalize_and_close()

    def cancel_and_close(self):
        self.on_close_requested()

    def on_close_requested(self):
        if self.is_dirty():
            if not messagebox.askyesno(
                "変更の破棄確認",
                "録音マイクの変更が保存されていません。\n"
                "変更を破棄して画面を閉じますか？\n"
                "（破棄した場合、元のマイク設定に戻ります）",
                parent=self,
            ):
                return
            # 変更を破棄して元の設定に戻す
            self.saved_mic = self.initial_saved_mic
            self.saved_api = self.initial_saved_api

        self._finalize_and_close()

    def _cleanup_temp_files(self):
        """オンメモリテスト音声バッファのゼロ埋め解放および旧版残留一時ファイルの安全削除"""
        self._clear_test_audio_buffer()
        try:
            if self.test_audio_path and os.path.exists(self.test_audio_path):
                try:
                    os.remove(self.test_audio_path)
                except Exception:
                    pass
            self.test_audio_path = None
            if os.path.exists(self.temp_dir):
                for f in os.listdir(self.temp_dir):
                    if (f.startswith("temp_recording_") or f.startswith("test_temp_") or f.startswith("test_mic_")) and f.endswith(".wav"):
                        try:
                            os.remove(os.path.join(self.temp_dir, f))
                        except Exception:
                            pass
        except Exception:
            pass
