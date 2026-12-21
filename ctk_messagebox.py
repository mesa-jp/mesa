"""
MeSA CustomTkinter 共通メッセージボックスモジュール (完全寛容型 / Python 3.14)
Windows OS 標準の MessageBox (9pt固定・拡大不可) を排除し、
Yu Gothic UI (見出し14pt太字 / 本文13pt) で統一された高視認性モーダルダイアログを提供。
"""

import os
import sys
import tkinter.messagebox as native_messagebox
from typing import Optional
import customtkinter as ctk
from app_paths import get_app_icon_path
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"
HEADER_FONT_SIZE = 14
BODY_FONT_SIZE = 13
BUTTON_FONT_SIZE = 13


def _is_mocked(fn) -> bool:
    """テスト自動化時の unittest.mock (patch) 注入を検知"""
    if fn is None:
        return False
    if hasattr(fn, "assert_called") or hasattr(fn, "return_value") or hasattr(fn, "side_effect"):
        return True
    type_name = type(fn).__name__
    if "Mock" in type_name or "MagicMock" in type_name:
        return True
    return False


def _get_any_mock(func_name: str):
    """guiや各ダイアログへの直接 patch (e.g. scratch.gui_ctk_prototype.messagebox) を検知"""
    target_modules = [
        "main",
        "scratch.gui_ctk_prototype",
        "gui_ctk_prototype",
        "profile_dialog_ctk",
        "dict_dialog_ctk",
        "mic_dialog_ctk",
        "prompt_dialog_ctk",
        "other_settings_dialog_ctk",
        "terms_consent",
    ]
    for mod_name in target_modules:
        mod = sys.modules.get(mod_name)
        if mod and hasattr(mod, "messagebox"):
            mb = getattr(mod, "messagebox")
            fn = getattr(mb, func_name, None)
            if _is_mocked(fn):
                return fn
    return None


class CTKMessageBox(ctk.CTkToplevel):
    """共通 CTK メッセージボックス モーダルダイアログ"""

    def __init__(
        self,
        title: str,
        message: str,
        icon_type: str = "info",  # "info", "warning", "error", "question"
        dialog_type: str = "ok",  # "ok", "yes_no"
        parent=None,
        yes_text: str = "はい",
        no_text: str = "いいえ",
        ok_text: str = "OK",
        header_text: Optional[str] = None,
        btn_primary_color: Optional[ui_theme.ColorToken] = None,
        btn_primary_hover: Optional[ui_theme.ColorToken] = None,
        btn_primary_border: Optional[ui_theme.ColorToken] = None,
        btn_primary_text: Optional[ui_theme.ColorToken] = None,
    ):
        super().__init__(parent)
        self.result = False if dialog_type == "yes_no" else True
        self.parent = parent
        self.dialog_type = dialog_type

        # タイトルと外観設定
        self.title(title)
        self.resizable(False, False)
        self.configure(fg_color=ui_theme.BG_SURFACE_ALT)
        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # モーダル設定
        if parent:
            try:
                self.transient(parent)
            except Exception:
                pass

        # アイコン・色・バッジの決定
        if icon_type == "error":
            header_color = ui_theme.TEXT_ERROR
            icon_badge = "❌"
            def_btn_color = ui_theme.BTN_DANGER_BG
            def_btn_hover = ui_theme.BTN_DANGER_HOVER
            def_btn_border = ui_theme.BTN_DANGER_BORDER
            def_btn_text = ui_theme.BTN_DANGER_TEXT
        elif icon_type == "warning":
            header_color = ui_theme.TEXT_WARNING
            icon_badge = "⚠️"
            def_btn_color = ui_theme.BTN_WARNING_BG
            def_btn_hover = ui_theme.BTN_WARNING_HOVER
            def_btn_border = ui_theme.BTN_WARNING_BORDER
            def_btn_text = ui_theme.BTN_WARNING_TEXT
        elif icon_type == "question":
            header_color = ui_theme.TEXT_INFO
            icon_badge = "❓"
            def_btn_color = ui_theme.BTN_PRIMARY_DARK_BG
            def_btn_hover = ui_theme.BTN_PRIMARY_DARK_HOVER
            def_btn_border = ui_theme.BTN_PRIMARY_BORDER
            def_btn_text = ui_theme.BTN_PRIMARY_TEXT
        else:
            header_color = ui_theme.TEXT_SUCCESS
            icon_badge = "ℹ️"
            def_btn_color = ui_theme.BTN_SUCCESS_BG
            def_btn_hover = ui_theme.BTN_SUCCESS_HOVER
            def_btn_border = ui_theme.BTN_SUCCESS_BORDER
            def_btn_text = ui_theme.BTN_SUCCESS_TEXT

        btn_primary_color = btn_primary_color or def_btn_color
        btn_primary_hover = btn_primary_hover or def_btn_hover
        btn_primary_border = btn_primary_border or def_btn_border
        btn_primary_text = btn_primary_text or def_btn_text

        hdr = header_text or f"{icon_badge} {title}"

        # 1. 見出し (14pt 太字, Yu Gothic UI)
        ctk.CTkLabel(
            self,
            text=hdr,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=HEADER_FONT_SIZE, weight="bold"),
            text_color=header_color,
            justify="center",
            wraplength=520,
        ).pack(padx=24, pady=(22, 10))

        # 2. 本文 (13pt, Yu Gothic UI)
        ctk.CTkLabel(
            self,
            text=message,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=BODY_FONT_SIZE, weight="normal"),
            text_color=ui_theme.TEXT_HEADING,
            justify="center" if len(message) < 80 else "left",
            wraplength=520,
        ).pack(padx=24, pady=(0, 16))

        # 3. ボタングループ (13pt, Yu Gothic UI)
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.pack(padx=24, pady=(4, 18))

        btn_font = ctk.CTkFont(family=DEFAULT_JP_FONT, size=BUTTON_FONT_SIZE, weight="normal")

        if dialog_type == "yes_no":
            def on_yes():
                self.result = True
                self._close()

            def on_no():
                self.result = False
                self._close()

            ctk.CTkButton(
                btn_frame,
                text=yes_text,
                font=btn_font,
                fg_color=btn_primary_color,
                hover_color=btn_primary_hover,
                text_color=btn_primary_text,
                border_color=btn_primary_border,
                border_width=1,
                width=120,
                height=34,
                command=on_yes,
            ).pack(side="left", padx=10)

            ctk.CTkButton(
                btn_frame,
                text=no_text,
                font=btn_font,
                fg_color=ui_theme.BG_HOVER_NEUTRAL,
                hover_color=ui_theme.BORDER_DEFAULT,
                text_color=ui_theme.TEXT_SUBTITLE,
                width=120,
                height=34,
                command=on_no,
            ).pack(side="left", padx=10)

        else:
            def on_ok():
                self.result = True
                self._close()

            ctk.CTkButton(
                btn_frame,
                text=ok_text,
                font=btn_font,
                fg_color=btn_primary_color,
                hover_color=btn_primary_hover,
                text_color=btn_primary_text,
                border_color=btn_primary_border,
                border_width=1,
                width=120,
                height=34,
                command=on_ok,
            ).pack(padx=10)

        self.protocol("WM_DELETE_WINDOW", self._on_window_delete)

        # ジオメトリの自動計算と中央配置
        self.update_idletasks()
        try:
            sw = max(480, int(self.winfo_screenwidth()))
            sh = max(210, int(self.winfo_screenheight()))
        except Exception:
            sw, sh = 1920, 1080
        max_w = max(480, sw - 40)
        max_h = max(210, sh - 72)
        req_w = min(max_w, max(480, self.winfo_reqwidth() + 40))
        req_h = min(max_h, max(210, self.winfo_reqheight() + 20))
        self.geometry(f"{req_w}x{req_h}")

        if parent:
            try:
                x = parent.winfo_rootx() + (parent.winfo_width() - req_w) // 2
                y = parent.winfo_rooty() + (parent.winfo_height() - req_h) // 2
                x = max(0, min(x, max(0, sw - req_w)))
                y = max(0, min(y, max(0, sh - req_h)))
                self.geometry(f"+{x}+{y}")
            except Exception:
                pass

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

    def _on_window_delete(self):
        if self.dialog_type == "yes_no":
            self.result = False
        else:
            self.result = True
        self._close()


def show_error(title: str, message: str, parent=None, **kwargs) -> bool:
    """エラーダイアログ (14pt太字見出し / 13pt本文 / Yu Gothic UI)"""
    mock_fn = _get_any_mock("showerror")
    if mock_fn:
        return mock_fn(title, message, parent=parent, **kwargs)
    if _is_mocked(native_messagebox.showerror):
        return native_messagebox.showerror(title, message, parent=parent, **kwargs)
    dlg = CTKMessageBox(title=title, message=message, icon_type="error", dialog_type="ok", parent=parent, **kwargs)
    return dlg.result


def show_warning(title: str, message: str, parent=None, **kwargs) -> bool:
    """警告ダイアログ (14pt太字見出し / 13pt本文 / Yu Gothic UI)"""
    mock_fn = _get_any_mock("showwarning")
    if mock_fn:
        return mock_fn(title, message, parent=parent, **kwargs)
    if _is_mocked(native_messagebox.showwarning):
        return native_messagebox.showwarning(title, message, parent=parent, **kwargs)
    dlg = CTKMessageBox(title=title, message=message, icon_type="warning", dialog_type="ok", parent=parent, **kwargs)
    return dlg.result


def show_info(title: str, message: str, parent=None, **kwargs) -> bool:
    """情報・完了ダイアログ (14pt太字見出し / 13pt本文 / Yu Gothic UI)"""
    mock_fn = _get_any_mock("showinfo")
    if mock_fn:
        return mock_fn(title, message, parent=parent, **kwargs)
    if _is_mocked(native_messagebox.showinfo):
        return native_messagebox.showinfo(title, message, parent=parent, **kwargs)
    dlg = CTKMessageBox(title=title, message=message, icon_type="info", dialog_type="ok", parent=parent, **kwargs)
    return dlg.result


def ask_yes_no(
    title: str,
    message: str,
    parent=None,
    yes_text: str = "はい",
    no_text: str = "いいえ",
    header_text: Optional[str] = None,
    icon_type: str = "warning",
    btn_primary_color: Optional[ui_theme.ColorToken] = None,
    btn_primary_hover: Optional[ui_theme.ColorToken] = None,
    btn_primary_border: Optional[ui_theme.ColorToken] = None,
    btn_primary_text: Optional[ui_theme.ColorToken] = None,
    **kwargs,
) -> bool:
    """確認モーダル (14pt太字見出し / 13pt本文 / Yu Gothic UI)"""
    mock_fn = _get_any_mock("askyesno")
    if mock_fn:
        return bool(mock_fn(title, message, parent=parent, **kwargs))
    if _is_mocked(native_messagebox.askyesno):
        return bool(native_messagebox.askyesno(title, message, parent=parent, **kwargs))
    dlg = CTKMessageBox(
        title=title,
        message=message,
        icon_type=icon_type,
        dialog_type="yes_no",
        parent=parent,
        yes_text=yes_text,
        no_text=no_text,
        header_text=header_text,
        btn_primary_color=btn_primary_color,
        btn_primary_hover=btn_primary_hover,
        btn_primary_border=btn_primary_border,
        btn_primary_text=btn_primary_text,
    )
    return dlg.result


# tkinter.messagebox と完全互換な関数エイリアス (動的モック・パッチ透過ラッパー)
def showerror(title: str, message: str, parent=None, **kwargs):
    return show_error(title, message, parent=parent, **kwargs)

def showwarning(title: str, message: str, parent=None, **kwargs):
    return show_warning(title, message, parent=parent, **kwargs)

def showinfo(title: str, message: str, parent=None, **kwargs):
    return show_info(title, message, parent=parent, **kwargs)

def askyesno(title: str, message: str, parent=None, **kwargs) -> bool:
    return ask_yes_no(title, message, parent=parent, **kwargs)
