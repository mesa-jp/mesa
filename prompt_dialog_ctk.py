"""
MeSA (Medical SOAP Assistant) - CustomTkinter プロンプト設定画面
旧版 (v1.0.1-beta) のプロンプト設定画面のレイアウト・配色・操作性を忠実に再現。
完全寛容型ライセンス (非LGPL / Python 3.14) に準拠。

【主要機能】
1. SOAP生成指示の編集・保存・初期テンプレートへの復元 (soap_instructions.txt)
2. 診察時間情報の自動挿入ON/OFF設定 (app_settings.json: include_consultation_time)
3. 未保存変更がある場合の安全な破棄確認モーダル
4. アプリケーション固定安全指示 (audio_processor.py) との完全な分離保護
"""

import tkinter as tk
import ctk_messagebox as messagebox
import customtkinter as ctk

from config_manager import ConfigManager, AppSettingsStatus
from app_logger import setup_logger, get_safe_error_summary, PrivacySanitizingFilter
from app_paths import get_app_icon_path
from ime_helper import setup_ime_font
from text_edit_helper import setup_text_editing
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"


class PromptSettingsDialog(ctk.CTkToplevel):
    def __init__(self, parent=None, config_manager=None, on_settings_saved=None):
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager or ConfigManager()
        self.on_settings_saved = on_settings_saved
        self.logger = setup_logger()

        self.title("📝 プロンプト設定")
        self.geometry("640x480")
        self.minsize(580, 420)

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

        # 設定のロード (Fail-Closed: 指示文読込失敗時はデフォルト上書き防止のため安全に閉じる)
        try:
            self.initial_instructions = self.config_manager.load_soap_instructions()
        except Exception as e:
            self.logger.warning(f"Failed to load soap instructions: {get_safe_error_summary(e)}")
            try:
                self.withdraw()
            except Exception:
                pass
            try:
                self.grab_release()
            except Exception:
                pass
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror(
                "読込エラー",
                f"プロンプト設定ファイル (soap_instructions.txt) の読み込みに失敗しました:\n{safe_err}\n\n※既存のファイル内容は保護されています。",
                parent=parent,
            )
            self.destroy()
            return

        try:
            self.app_settings = self.config_manager.load_app_settings()
        except Exception as e:
            self.logger.warning(f"Failed to load app settings: {get_safe_error_summary(e)}")
            self.app_settings = {"include_consultation_time": True}

        self.configure(fg_color=ui_theme.BG_WINDOW)
        self.initial_include_time = bool(self.app_settings.get("include_consultation_time", True))

        # UI構築
        self._create_widgets()

        # 閉じるボタンのインターセプト
        self.protocol("WM_DELETE_WINDOW", self.on_close_requested)

    def _create_widgets(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=16, pady=12)

        # 1. 説明ラベル
        lbl_info = ctk.CTkLabel(
            container,
            text="AIへ音声と同時に渡すプロンプトを編集します。",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color=ui_theme.TEXT_SECONDARY,
            anchor="w",
            justify="left",
        )
        lbl_info.pack(fill="x", pady=(0, 6))

        # 2. テキスト編集エリア
        self.text_instructions = ctk.CTkTextbox(
            container,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
            wrap="word",
            undo=True,
        )
        self.text_instructions.pack(fill="both", expand=True, pady=(0, 10))
        self.text_instructions.insert("1.0", self.initial_instructions)
        try:
            self.text_instructions._textbox.edit_reset()
        except Exception:
            pass
        setup_ime_font(self.text_instructions)
        setup_text_editing(self.text_instructions, enable_undo=True)

        # 3. 診察時間自動挿入チェックボックス
        self.var_include_time = tk.BooleanVar(value=self.initial_include_time)
        self.chk_include_time = ctk.CTkCheckBox(
            container,
            text="診察時間を記録の先頭に自動挿入する (例: 09:15〜09:22 [診察時間: 約7分])",
            variable=self.var_include_time,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            fg_color=ui_theme.ACCENT_PRIMARY,
            hover_color=ui_theme.ACCENT_PRIMARY_HOVER,
            corner_radius=4,
        )
        self.chk_include_time.pack(fill="x", pady=(0, 12))

        # 4. フッターボタン行
        footer = ctk.CTkFrame(container, fg_color="transparent")
        footer.pack(fill="x", side="bottom")

        # 左側ボタン群: 設定を保存 / 初期設定に戻す
        left_btn_frame = ctk.CTkFrame(footer, fg_color="transparent")
        left_btn_frame.pack(side="left")

        self.btn_save_keep = ctk.CTkButton(
            left_btn_frame,
            text="💾 設定を保存",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            fg_color=ui_theme.BTN_SAVE_GREEN_BG,
            hover_color=ui_theme.BTN_SAVE_GREEN_HOVER,
            text_color=ui_theme.BTN_SUCCESS_TEXT,
            border_color=ui_theme.BTN_SUCCESS_BORDER,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.save_settings_in_place,
        )
        self.btn_save_keep.pack(side="left", padx=(0, 8))

        self.btn_reset_default = ctk.CTkButton(
            left_btn_frame,
            text="↺ SOAP指示文を初期化",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.TINT_RED_BG,
            hover_color=ui_theme.TINT_RED_HOVER,
            text_color=ui_theme.TINT_RED_TEXT,
            border_color=ui_theme.TINT_RED_BORDER,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.reset_to_default,
        )
        self.btn_reset_default.pack(side="left")

        # 右側ボタン群: 保存せずに閉じる / 保存して閉じる
        self.btn_save_close = ctk.CTkButton(
            footer,
            text="保存して閉じる",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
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
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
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

    # ------------------------------------------------------------------
    # 変更検知と保存
    # ------------------------------------------------------------------
    def is_modified(self) -> bool:
        current_text = self.text_instructions.get("1.0", "end-1c")
        current_chk = bool(self.var_include_time.get())
        return (current_text != self.initial_instructions) or (current_chk != self.initial_include_time)

    def _commit_settings_to_storage(self) -> bool:
        current_text = self.text_instructions.get("1.0", "end-1c")
        current_chk = bool(self.var_include_time.get())
        chk_changed = current_chk != getattr(self, "initial_include_time", None)

        try:
            # 1. 診察時間設定を変更する場合、部分保存を防ぐため事前に app_settings.json を検証
            cur_settings = None
            if chk_changed:
                cur_settings, st, _ = self.config_manager.load_app_settings_with_status()
                if st in (AppSettingsStatus.CORRUPT, AppSettingsStatus.IO_ERROR) or not self.config_manager.is_app_settings_save_permitted():
                    messagebox.showerror(
                        "保存エラー",
                        "一般設定ファイル (app_settings.json) の読み込みまたは書き込みに問題があるため、保存を中止しました。\n既存のファイル内容は保護されています。",
                        parent=self,
                    )
                    return False

            # 2. soap_instructions.txt の保存
            self.config_manager.save_soap_instructions(current_text)

            # 3. app_settings.json の include_consultation_time 保存（変更時のみ）
            if chk_changed and cur_settings is not None:
                cur_settings["include_consultation_time"] = current_chk
                self.config_manager.save_app_settings(cur_settings)

            self.initial_instructions = current_text
            self.initial_include_time = current_chk

            if self.on_settings_saved:
                self.on_settings_saved({
                    "soap_instructions": current_text,
                    "include_consultation_time": current_chk,
                })
            return True
        except Exception as e:
            self.logger.error(f"Failed to save prompt settings: {get_safe_error_summary(e)}")
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("保存エラー", f"設定の保存中にエラーが発生しました:\n{safe_err}", parent=self)
            return False

    def _close(self):
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def save_settings_in_place(self):
        if self._commit_settings_to_storage():
            messagebox.showinfo("保存完了", "プロンプト設定を保存しました。そのまま編集を継続できます。", parent=self)

    def save_and_close(self):
        if self._commit_settings_to_storage():
            self._close()

    def reset_to_default(self):
        """SOAP生成指示を初期テンプレートに戻す"""
        if not messagebox.askyesno(
            "初期設定への復元確認",
            "SOAP生成指示文を初期状態に戻しますか？（診察時間の含める設定は変更されません）",
            parent=self,
        ):
            return

        self.text_instructions.delete("1.0", "end")
        self.text_instructions.insert("1.0", ConfigManager.DEFAULT_SOAP_INSTRUCTIONS)

    def cancel_and_close(self):
        self.on_close_requested()

    def on_close_requested(self):
        if self.is_modified():
            if not messagebox.askyesno(
                "変更の破棄確認",
                "編集中の内容が保存されていません。\n変更を破棄して画面を閉じますか？",
                parent=self,
            ):
                return
        self._close()
