"""
MeSA (Medical SOAP Assistant) - Other Settings & Info Dialog (Phase 2B).

Consolidates secondary preferences and support links without cluttering the
main window:
  - Global hotkey toggles (Ctrl+Alt+R, Ctrl+Alt+M) with live registration status
  - miniGUI preferences (always-on-top, vertical/horizontal layout)
  - API-key-free settings export / import (with confirmation dialog)
  - Quick links (logs folder, official site, THIRD_PARTY_NOTICES.md)
  - Copyright & contact email with one-click copy (no mailto:)
"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Dict, Optional

import customtkinter as ctk

import ctk_messagebox as messagebox
from app_logger import PrivacySanitizingFilter, get_safe_error_summary
from app_paths import get_app_icon_path, get_distribution_doc_path, get_logs_dir
from config_manager import ConfigManager, MESA_OFFICIAL_HOMEPAGE_URL
from hotkey_manager import (
    ACTION_MINIGUI_TOGGLE,
    ACTION_RECORD_TOGGLE,
    HotkeyRegistrationResult,
)
from settings_transfer import (
    SettingsTransferError,
    apply_settings_backup,
    export_settings_backup,
    parse_and_validate_backup,
)
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"
AUTHOR_COPYRIGHT = "© MZCMYK"
AUTHOR_CONTACT_EMAIL = "mzcmyk@gmail.com"


def _app_font(size: int = 12, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=DEFAULT_JP_FONT, size=size, weight=weight)


def open_local_path_safely(path: Path) -> None:
    """Open an existing local folder or document with the OS default handler."""
    target = str(path.resolve())
    if sys.platform == "win32":
        try:
            os.startfile(target)  # type: ignore[attr-defined]
        except OSError as exc:
            # Windows で .md / .txt の関連付けが無い PC (WinError 1155) ではメモ帳へフォールバック
            if (
                getattr(exc, "winerror", None) == 1155
                and path.suffix.lower() in (".md", ".txt")
                and path.is_file()
            ):
                subprocess.Popen(["notepad.exe", target])
            else:
                raise
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def _format_hotkey_status(result: Optional[HotkeyRegistrationResult], enabled: bool) -> tuple[str, ui_theme.ColorToken]:
    if not enabled:
        return "（無効）", ui_theme.TEXT_MUTED
    if result is None:
        return "（保存後に反映）", ui_theme.TEXT_MUTED
    if result.registered:
        return "（登録済み）", ui_theme.TEXT_SUCCESS
    if result.message:
        return f"（未登録: {result.message}）", ui_theme.TEXT_WARNING_DARK
    return "（未登録）", ui_theme.TEXT_WARNING_DARK


class OtherSettingsDialog(ctk.CTkToplevel):
    """Modal dialog for global hotkeys, miniGUI layout, backup, and app info."""

    def __init__(
        self,
        parent,
        config_manager: ConfigManager,
        *,
        hotkey_results: Optional[Dict[str, HotkeyRegistrationResult]] = None,
        on_settings_saved: Optional[Callable[[dict], None]] = None,
        on_backup_imported: Optional[Callable[[list[str]], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager
        self._hotkey_results = dict(hotkey_results or {})
        self._on_settings_saved = on_settings_saved
        self._on_backup_imported = on_backup_imported
        self._copy_reset_after_id: Optional[str] = None

        self.title("その他設定・情報")
        self.geometry("620x698")
        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_WINDOW)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._close)

        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        prefs = self.config_manager.get_ui_preferences()
        self.var_hk_record = ctk.BooleanVar(value=bool(prefs["hotkey_record_enabled"]))
        self.var_hk_minigui = ctk.BooleanVar(value=bool(prefs["hotkey_minigui_enabled"]))
        self.var_topmost = ctk.BooleanVar(value=bool(prefs["minigui_topmost"]))
        self.var_layout = ctk.StringVar(value=str(prefs["minigui_layout"]))
        self.var_appearance = ctk.StringVar(
            value=ui_theme.normalize_appearance_mode(prefs.get("appearance_mode", ui_theme.DEFAULT_APPEARANCE_MODE))
        )
        self.var_retention_mode = ctk.StringVar(
            value=str(prefs.get("audio_retention_mode", ConfigManager.DEFAULT_AUDIO_RETENTION_MODE))
        )

        self._build_ui()
        self._center_on_parent()

    def _center_on_parent(self) -> None:
        try:
            self.update_idletasks()
            pw = self.parent.winfo_width()
            ph = self.parent.winfo_height()
            px = self.parent.winfo_rootx()
            py = self.parent.winfo_rooty()
            w = self.winfo_width()
            h = self.winfo_height()
            x = max(16, px + (pw - w) // 2)
            y = max(16, py + (ph - h) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

    def _make_card(self, parent, title: str, *, header_note: str = "") -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            parent,
            fg_color=ui_theme.BG_SURFACE,
            border_color=ui_theme.BORDER_DEFAULT,
            border_width=1,
            corner_radius=6,
        )
        card.pack(fill="x", padx=14, pady=(0, 8))
        header = ctk.CTkFrame(card, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            header,
            text=title,
            font=_app_font(size=13, weight="bold"),
            text_color=ui_theme.TEXT_HEADING,
            anchor="w",
        ).pack(side="left")
        if header_note:
            ctk.CTkLabel(
                header,
                text=header_note,
                font=_app_font(size=11),
                text_color=ui_theme.TEXT_MUTED,
                anchor="e",
            ).pack(side="right")
        return card

    def _build_ui(self) -> None:
        # Reserve bottom action bar first so Save/Cancel are never clipped
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=(4, 12))

        ctk.CTkButton(
            bottom,
            text="保存して閉じる",
            height=34,
            width=138,
            fg_color=ui_theme.BTN_PRIMARY_DEEP_BG,
            hover_color=ui_theme.BTN_PRIMARY_DEEP_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._on_save_and_close,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            bottom,
            text="キャンセル",
            height=34,
            width=110,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_NEUTRAL,
            text_color=ui_theme.TEXT_SUBTITLE,
            border_color=ui_theme.BORDER_INPUT,
            border_width=1,
            font=_app_font(size=12),
            command=self._close,
        ).pack(side="right")

        wrapper = ctk.CTkFrame(self, fg_color="transparent")
        wrapper.pack(side="top", fill="both", expand=True, pady=(10, 4))

        # 1. Global hotkeys
        card_hk = self._make_card(wrapper, "グローバルショートカット")

        row_r = ctk.CTkFrame(card_hk, fg_color="transparent")
        row_r.pack(fill="x", padx=12, pady=2)
        self.chk_hk_record = ctk.CTkCheckBox(
            row_r,
            text="録音開始／終了（Ctrl + Alt + R）を有効にする",
            variable=self.var_hk_record,
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.chk_hk_record.pack(side="left")
        r_txt, r_col = _format_hotkey_status(
            self._hotkey_results.get(ACTION_RECORD_TOGGLE), self.var_hk_record.get()
        )
        self.lbl_hk_record_status = ctk.CTkLabel(
            row_r,
            text=f"現在状態: {r_txt}",
            font=_app_font(size=11),
            text_color=r_col,
            anchor="e",
        )
        self.lbl_hk_record_status.pack(side="right", padx=(8, 0))

        row_m = ctk.CTkFrame(card_hk, fg_color="transparent")
        row_m.pack(fill="x", padx=12, pady=2)
        self.chk_hk_minigui = ctk.CTkCheckBox(
            row_m,
            text="miniGUI 切替（Ctrl + Alt + M）を有効にする",
            variable=self.var_hk_minigui,
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.chk_hk_minigui.pack(side="left")
        m_txt, m_col = _format_hotkey_status(
            self._hotkey_results.get(ACTION_MINIGUI_TOGGLE), self.var_hk_minigui.get()
        )
        self.lbl_hk_minigui_status = ctk.CTkLabel(
            row_m,
            text=f"現在状態: {m_txt}",
            font=_app_font(size=11),
            text_color=m_col,
            anchor="e",
        )
        self.lbl_hk_minigui_status.pack(side="right", padx=(8, 0))

        ctk.CTkLabel(
            card_hk,
            text="※ Ctrl+Alt+R は開始・終了のトグル動作です。他アプリと競合時は登録をスキップします。",
            font=_app_font(size=11),
            text_color=ui_theme.TEXT_MUTED,
            anchor="w",
        ).pack(fill="x", padx=12, pady=(2, 8))

        # 2. Appearance theme (Step 3)
        card_theme = self._make_card(
            wrapper,
            "外観テーマ",
            header_note="※ 保存時にメイン画面・miniGUI へ即時反映",
        )
        theme_row = ctk.CTkFrame(card_theme, fg_color="transparent")
        theme_row.pack(fill="x", padx=12, pady=(2, 9))
        self.rb_theme_system = ctk.CTkRadioButton(
            theme_row,
            text="システム連動（推奨）",
            variable=self.var_appearance,
            value="system",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_theme_system.pack(side="left", padx=(0, 16))
        self.rb_theme_light = ctk.CTkRadioButton(
            theme_row,
            text="ライト",
            variable=self.var_appearance,
            value="light",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_theme_light.pack(side="left", padx=(0, 16))
        self.rb_theme_dark = ctk.CTkRadioButton(
            theme_row,
            text="ダーク",
            variable=self.var_appearance,
            value="dark",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_theme_dark.pack(side="left")

        # 3. miniGUI display preferences
        card_mini = self._make_card(
            wrapper,
            "miniGUI 表示",
            header_note="※ 録音停止時も自動復帰なし（「↗ 戻す」または × で復帰）",
        )

        self.chk_topmost = ctk.CTkCheckBox(
            card_mini,
            text="miniGUI を常に最前面に固定する",
            variable=self.var_topmost,
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.chk_topmost.pack(anchor="w", padx=12, pady=(2, 5))

        layout_row = ctk.CTkFrame(card_mini, fg_color="transparent")
        layout_row.pack(fill="x", padx=12, pady=(0, 9))
        ctk.CTkLabel(
            layout_row,
            text="レイアウト:",
            font=_app_font(size=12, weight="bold"),
            text_color=ui_theme.TEXT_SUBTITLE,
        ).pack(side="left", padx=(0, 10))
        self.rb_vertical = ctk.CTkRadioButton(
            layout_row,
            text="縦長コンパクト（3段）",
            variable=self.var_layout,
            value="vertical",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_vertical.pack(side="left", padx=(0, 16))
        self.rb_horizontal = ctk.CTkRadioButton(
            layout_row,
            text="横長バー（1列）",
            variable=self.var_layout,
            value="horizontal",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_horizontal.pack(side="left")

        # 3.5. Post-send audio retention mode (Step 2C)
        card_ret = self._make_card(
            wrapper,
            "送信後の音声の扱い",
            header_note="※ 次回の新規送信から適用（一時保持中の音声は通常終了時に自動削除）",
        )
        self.rb_ret_keep = ctk.CTkRadioButton(
            card_ret,
            text="一時保持して聞き直す（推奨・通常終了時に暗号化音声と復号鍵を自動削除）",
            variable=self.var_retention_mode,
            value="keep_until_confirm_or_exit",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_ret_keep.pack(anchor="w", padx=12, pady=(2, 4))
        self.rb_ret_delete = ctk.CTkRadioButton(
            card_ret,
            text="SOAP 表示直後に即時削除する（従来どおり・聞き直し不可）",
            variable=self.var_retention_mode,
            value="delete_on_soap_receipt",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_PRIMARY,
        )
        self.rb_ret_delete.pack(anchor="w", padx=12, pady=(0, 8))

        # 4. Settings backup (no duplicate API-key-free label in title)
        card_backup = self._make_card(wrapper, "設定のエクスポート／インポート")
        ctk.CTkLabel(
            card_backup,
            text="対象: プロンプト・補助辞書・一般設定（API キー・プロファイル・録音データ・同意履歴は除外）",
            font=_app_font(size=11),
            text_color=ui_theme.TEXT_TERTIARY,
            wraplength=564,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 6))

        btn_backup_row = ctk.CTkFrame(card_backup, fg_color="transparent")
        btn_backup_row.pack(fill="x", padx=12, pady=(0, 9))
        self.btn_export = ctk.CTkButton(
            btn_backup_row,
            text="設定をエクスポート...",
            height=30,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_NEUTRAL,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.TEXT_MUTED,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._on_export_settings,
        )
        self.btn_export.pack(side="left", padx=(0, 8))
        self.btn_import = ctk.CTkButton(
            btn_backup_row,
            text="設定をインポート...",
            height=30,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            hover_color=ui_theme.BG_HOVER_NEUTRAL,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.TEXT_MUTED,
            border_width=1,
            font=_app_font(size=12, weight="bold"),
            command=self._on_import_settings,
        )
        self.btn_import.pack(side="left")

        # 5. Support & Info
        card_info = self._make_card(wrapper, "サポート・情報")
        link_row = ctk.CTkFrame(card_info, fg_color="transparent")
        link_row.pack(fill="x", padx=12, pady=(1, 6))

        for label, cmd in (
            ("ログフォルダを開く", self._on_open_logs_folder),
            ("公式サイトを開く", self._on_open_official_site),
            ("ライセンス通知を開く", self._on_open_license_notice),
        ):
            ctk.CTkButton(
                link_row,
                text=label,
                height=28,
                fg_color=ui_theme.BG_NEUTRAL_BTN,
                hover_color=ui_theme.BG_HOVER_NEUTRAL,
                text_color=ui_theme.TEXT_HEADING,
                border_color=ui_theme.BORDER_INPUT,
                border_width=1,
                font=_app_font(size=11, weight="bold"),
                command=cmd,
            ).pack(side="left", padx=(0, 8))

        contact_row = ctk.CTkFrame(card_info, fg_color="transparent")
        contact_row.pack(fill="x", padx=12, pady=(0, 2))
        ctk.CTkLabel(
            contact_row,
            text=f"{AUTHOR_COPYRIGHT}  ｜  連絡先: {AUTHOR_CONTACT_EMAIL}",
            font=_app_font(size=12),
            text_color=ui_theme.TEXT_SUBTITLE,
        ).pack(side="left")
        self.btn_copy_email = ctk.CTkButton(
            contact_row,
            text="コピー",
            width=64,
            height=24,
            fg_color=ui_theme.TINT_BLUE_LIGHT_BG,
            hover_color=ui_theme.TINT_BLUE_LIGHT_HOVER,
            text_color=ui_theme.TINT_BLUE_LIGHT_TEXT,
            border_color=ui_theme.TINT_BLUE_LIGHT_BORDER,
            border_width=1,
            font=_app_font(size=11, weight="bold"),
            command=self._on_copy_email,
        )
        self.btn_copy_email.pack(side="left", padx=(8, 0))

        ctk.CTkLabel(
            card_info,
            text="※ お問い合わせに患者情報・実音声・API キー等は含めないでください。",
            font=_app_font(size=11),
            text_color=ui_theme.TEXT_MUTED,
            anchor="w",
        ).pack(fill="x", padx=12, pady=(0, 8))

        # Auto-fit height within screen bounds if system font / DPI scaling requires more room
        try:
            self.update_idletasks()
            req_h = self.winfo_reqheight()
            sh = int(self.winfo_screenheight() or 900)
            max_h = max(480, sh - 72)
            final_h = min(max_h, max(616, req_h))
            self.geometry(f"620x{final_h}")
        except Exception:
            pass

    def _cancel_copy_reset_timer(self) -> None:
        after_id = getattr(self, "_copy_reset_after_id", None)
        if after_id is not None:
            self._copy_reset_after_id = None
            try:
                self.after_cancel(after_id)
            except Exception:
                pass

    def _close(self) -> None:
        self._cancel_copy_reset_timer()
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass

    def _refresh_hotkey_status_labels(self) -> None:
        r_txt, r_col = _format_hotkey_status(
            self._hotkey_results.get(ACTION_RECORD_TOGGLE), bool(self.var_hk_record.get())
        )
        m_txt, m_col = _format_hotkey_status(
            self._hotkey_results.get(ACTION_MINIGUI_TOGGLE), bool(self.var_hk_minigui.get())
        )
        if hasattr(self, "lbl_hk_record_status"):
            self.lbl_hk_record_status.configure(text=f"現在状態: {r_txt}", text_color=r_col)
        if hasattr(self, "lbl_hk_minigui_status"):
            self.lbl_hk_minigui_status.configure(text=f"現在状態: {m_txt}", text_color=m_col)

    def _on_save_and_close(self) -> None:
        try:
            saved = self.config_manager.save_ui_preferences(
                hotkey_record_enabled=bool(self.var_hk_record.get()),
                hotkey_minigui_enabled=bool(self.var_hk_minigui.get()),
                minigui_topmost=bool(self.var_topmost.get()),
                minigui_layout=str(self.var_layout.get()),
                appearance_mode=str(self.var_appearance.get()),
                audio_retention_mode=str(self.var_retention_mode.get()),
            )
        except Exception as e:
            messagebox.show_error(
                "保存エラー",
                f"設定の保存中にエラーが発生しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )
            return

        if self._on_settings_saved is not None:
            self._on_settings_saved(saved)
        self._close()

    def _on_export_settings(self) -> None:
        out_path = filedialog.asksaveasfilename(
            parent=self,
            title="設定バックアップの保存先を選択",
            defaultextension=".json",
            initialfile="mesa_settings_backup.json",
            filetypes=[("JSON ファイル", "*.json"), ("すべてのファイル", "*.*")],
        )
        if not out_path:
            return
        try:
            payload = export_settings_backup(self.config_manager, out_path)
            term_count = len(payload.get("sections", {}).get("dictionary", {}).get("terms", []))
            messagebox.show_info(
                "エクスポート完了",
                f"設定バックアップを保存しました。\n"
                f"（補助辞書 {term_count} 件・プロンプト・一般設定を含む）\n\n"
                "※ API キー・接続プロファイル・録音データ・同意履歴は含まれていません。",
                parent=self,
            )
        except Exception as e:
            messagebox.show_error(
                "エクスポート失敗",
                f"設定のエクスポートに失敗しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _on_import_settings(self) -> None:
        in_path = filedialog.askopenfilename(
            parent=self,
            title="読み込む設定バックアップを選択",
            filetypes=[("JSON ファイル", "*.json"), ("すべてのファイル", "*.*")],
        )
        if not in_path:
            return
        try:
            parsed = parse_and_validate_backup(in_path)
        except SettingsTransferError as e:
            messagebox.show_error(
                "インポート不可",
                f"バックアップファイルを検証できませんでした:\n{PrivacySanitizingFilter.sanitize_text(str(e))}",
                parent=self,
            )
            return
        except Exception as e:
            messagebox.show_error(
                "読み込みエラー",
                f"ファイルの読み込みに失敗しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )
            return

        if not messagebox.ask_yes_no(
            "設定インポートの確認",
            parsed.describe_for_confirmation(),
            parent=self,
        ):
            return

        try:
            applied = apply_settings_backup(self.config_manager, parsed)
        except Exception as e:
            messagebox.show_error(
                "インポート失敗",
                f"設定の適用中にエラーが発生しました:\n{get_safe_error_summary(e)}",
                parent=self,
            )
            return

        # Sync dialog controls immediately to imported general settings
        prefs = self.config_manager.get_ui_preferences()
        self.var_hk_record.set(bool(prefs["hotkey_record_enabled"]))
        self.var_hk_minigui.set(bool(prefs["hotkey_minigui_enabled"]))
        self.var_topmost.set(bool(prefs["minigui_topmost"]))
        self.var_layout.set(str(prefs["minigui_layout"]))
        self.var_appearance.set(ui_theme.normalize_appearance_mode(prefs.get("appearance_mode")))
        self.var_retention_mode.set(
            str(prefs.get("audio_retention_mode", ConfigManager.DEFAULT_AUDIO_RETENTION_MODE))
        )

        if self._on_backup_imported is not None:
            updated_results = self._on_backup_imported(applied)
            if isinstance(updated_results, dict):
                self._hotkey_results = dict(updated_results)
        self._refresh_hotkey_status_labels()

        messagebox.show_info(
            "インポート完了",
            "選択されたバックアップの内容を設定へ反映しました。",
            parent=self,
        )

    def _on_open_logs_folder(self) -> None:
        try:
            open_local_path_safely(get_logs_dir())
        except Exception as e:
            messagebox.show_error(
                "フォルダ起動エラー",
                f"ログフォルダを開けませんでした:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _on_open_official_site(self) -> None:
        try:
            webbrowser.open(MESA_OFFICIAL_HOMEPAGE_URL)
        except Exception as e:
            messagebox.show_error(
                "ブラウザ起動エラー",
                f"公式サイトを開けませんでした:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _on_open_license_notice(self) -> None:
        notice_path = get_distribution_doc_path("THIRD_PARTY_NOTICES.md")
        if notice_path is None:
            messagebox.show_warning(
                "ファイル未検出",
                "THIRD_PARTY_NOTICES.md が見つかりませんでした。\n"
                "配布フォルダ内のファイルを直接ご確認ください。",
                parent=self,
            )
            return
        try:
            open_local_path_safely(notice_path)
        except Exception as e:
            messagebox.show_error(
                "ファイル起動エラー",
                f"ライセンス通知ファイルを開けませんでした:\n{get_safe_error_summary(e)}",
                parent=self,
            )

    def _reset_copy_email_label(self) -> None:
        self._copy_reset_after_id = None
        try:
            if self.winfo_exists() and self.btn_copy_email.winfo_exists():
                self.btn_copy_email.configure(text="コピー")
        except Exception:
            pass

    def _on_copy_email(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(AUTHOR_CONTACT_EMAIL)
            self.update_idletasks()
            self._cancel_copy_reset_timer()
            self.btn_copy_email.configure(text="コピー済")
            self._copy_reset_after_id = self.after(1500, self._reset_copy_email_label)
        except Exception as e:
            messagebox.show_error(
                "コピー失敗",
                f"メールアドレスをコピーできませんでした:\n{get_safe_error_summary(e)}",
                parent=self,
            )
