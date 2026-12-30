"""MeSA テキスト入力欄向け 編集ショートカット・右クリックメニュー共通ヘルパー（Step 2A）。

【解決する課題】
1. Windows 環境で日本語 IME が ON（ひらがな／全角モード）のまま `Ctrl+C / X / V / A / Z / Y`
   を押下すると、Tcl/Tk 9.0 標準の `keysym` ベース仮想イベントが一致せず無反応になる問題。
   → `<KeyPress>` で Control 修飾（Alt 非押下）＋ Windows 仮想キーコード（`keycode`）を
   直接判定し、`return "break"` で二重発火（二重貼り付け等）を防止する。
2. `CTkTextbox` の `undo` が既定で無効な問題（`Ctrl+Z / Y` が効かない）。
   → 対象 `tk.Text` の `undo=True` を明示有効化し、Paste / Cut を 1 操作単位の Undo へまとめる。
3. API キー等の伏字欄（`show="*"`）における機密保護。
   → 伏字状態または `allow_copy=False` の入力欄では `Ctrl+C` / `Ctrl+X` および右クリックの
   「コピー」「切り取り」を抑止し、`Ctrl+V` / `Ctrl+A` のみ許可する。
4. `CTkEntry` プレースホルダー保護と変更通知連携。
   → プレースホルダー表示中の貼り付け時は先に解除し、プレースホルダー文字列自体のコピーを防止する。
   また右クリックからの貼り付け・切り取り等（`<KeyRelease>` 非発火）でも変更コールバックを通知する。
"""

from __future__ import annotations

import sys
import tkinter as tk
from typing import Any, Callable, Optional

import ui_theme

# Windows 仮想キーコード (VK_*)
VK_A = 65
VK_C = 67
VK_V = 86
VK_X = 88
VK_Y = 89
VK_Z = 90

_CTRL_MASK = 0x0004
_SHIFT_MASK = 0x0001
# Windows の Tcl/Tk では 0x0008 (Mod1Mask) は NumLock であり、Alt は 0x20000 (ALT_MASK) のみ。
# 0x0008 を Alt 扱いすると NumLock ON 時に全ショートカットが無効化されるため OS 別に厳密定義する。
_ALT_MASKS = 0x20000 if sys.platform == "win32" else (0x0008 | 0x20000)


def resolve_inner_text_widget(widget: Any) -> Any:
    """CTkTextbox / CTkEntry / CTkComboBox から内部の tk.Text / tk.Entry を取得する。"""
    if widget is None:
        return None
    inner = getattr(widget, "_textbox", None)
    if inner is not None:
        return inner
    inner = getattr(widget, "_entry", None)
    if inner is not None:
        return inner
    return widget


def is_placeholder_active(widget: Any) -> bool:
    """CustomTkinter CTkEntry のプレースホルダーが現在表示中かどうかを返す。"""
    return bool(getattr(widget, "_placeholder_text_active", False))


def is_masked_secret_widget(widget: Any, target: Any, *, allow_copy: bool = True) -> bool:
    """コピー／切り取りを抑止すべき伏字・秘密情報入力欄かどうかを判定する。"""
    if not allow_copy:
        return True
    if isinstance(target, tk.Entry):
        try:
            if str(target.cget("show") or ""):
                return True
        except Exception:
            pass
        if is_placeholder_active(widget):
            pre_args = getattr(widget, "_pre_placeholder_arguments", None)
            if isinstance(pre_args, dict) and str(pre_args.get("show") or ""):
                return True
    return False


def is_editable_widget(target: Any) -> bool:
    """対象ウィジェットが編集可能（disabled / readonly でない）かを判定する。"""
    try:
        return str(target.cget("state")) not in ("disabled", "readonly")
    except Exception:
        return True


def _is_undo_enabled(target: Any) -> bool:
    if not isinstance(target, tk.Text):
        return False
    try:
        val = target.cget("undo")
        return bool(int(val)) if isinstance(val, (int, str)) else bool(val)
    except Exception:
        return False


def _deactivate_placeholder_if_needed(widget: Any, target: Any) -> None:
    """CTkEntry のプレースホルダー表示中に貼り付け等を行う前に安全に解除する。"""
    if not is_placeholder_active(widget):
        return
    deactivate = getattr(widget, "_deactivate_placeholder", None)
    if callable(deactivate):
        try:
            deactivate()
            return
        except Exception:
            pass
    try:
        target.focus_set()
    except Exception:
        pass


class TextEditingController:
    """単一のテキスト／エントリウィジェットに対する編集ショートカット・右クリックメニュー制御。"""

    def __init__(
        self,
        widget: Any,
        *,
        allow_copy: bool = True,
        enable_undo: Optional[bool] = None,
        enable_context_menu: bool = True,
        copy_transform: Optional[Callable[[str], str]] = None,
        transform_on_cut: bool = False,
        before_cut: Optional[Callable[[], None]] = None,
        before_paste: Optional[Callable[[], None]] = None,
        on_text_modified: Optional[Callable[[], None]] = None,
    ) -> None:
        self.widget = widget
        self.target = resolve_inner_text_widget(widget)
        self.allow_copy = bool(allow_copy)
        self.enable_context_menu = bool(enable_context_menu)
        self.copy_transform = copy_transform
        self.transform_on_cut = bool(transform_on_cut)
        self.before_cut = before_cut
        self.before_paste = before_paste
        self.on_text_modified = on_text_modified
        self._context_menu: Optional[tk.Menu] = None

        if self.target is None:
            return

        if isinstance(self.target, tk.Text) and enable_undo:
            try:
                self.target.configure(undo=True, autoseparators=True, maxundo=100)
            except Exception:
                pass

        self.target.bind("<KeyPress>", self._on_key_press, add="+")
        if self.enable_context_menu:
            self.target.bind("<Button-3>", self._on_right_click, add="+")

    def _notify_modified(self) -> None:
        cb = self.on_text_modified
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def _has_selection(self) -> bool:
        if is_placeholder_active(self.widget):
            return False
        try:
            if isinstance(self.target, tk.Text):
                return bool(self.target.tag_ranges("sel"))
            if isinstance(self.target, tk.Entry):
                return bool(self.target.selection_present())
        except Exception:
            return False
        return False

    def _get_selected_text(self) -> Optional[str]:
        if is_placeholder_active(self.widget):
            return None
        try:
            if isinstance(self.target, tk.Text):
                if not self.target.tag_ranges("sel"):
                    return None
                return str(self.target.get("sel.first", "sel.last"))
            if isinstance(self.target, tk.Entry):
                if not self.target.selection_present():
                    return None
                first = int(self.target.index("sel.first"))
                last = int(self.target.index("sel.last"))
                return str(self.target.get())[first:last]
        except Exception:
            return None
        return None

    def _has_clipboard_text(self) -> bool:
        try:
            text = self.target.clipboard_get()
            return isinstance(text, str) and len(text) > 0
        except Exception:
            return False

    def _has_any_text(self) -> bool:
        if is_placeholder_active(self.widget):
            return False
        try:
            if isinstance(self.target, tk.Text):
                return len(self.target.get("1.0", "end-1c")) > 0
            if isinstance(self.target, tk.Entry):
                return len(self.target.get()) > 0
        except Exception:
            return False
        return False

    def copy(self, *, apply_transform: bool = True) -> bool:
        if is_masked_secret_widget(self.widget, self.target, allow_copy=self.allow_copy):
            return False
        selected = self._get_selected_text()
        if selected is None or selected == "":
            return False
        if apply_transform and callable(self.copy_transform):
            try:
                selected = str(self.copy_transform(selected))
            except Exception:
                pass
        try:
            self.target.clipboard_clear()
            self.target.clipboard_append(selected)
            return True
        except Exception:
            return False

    def cut(self) -> bool:
        if not is_editable_widget(self.target):
            return False
        if is_masked_secret_widget(self.widget, self.target, allow_copy=self.allow_copy):
            return False
        if callable(self.before_cut):
            try:
                self.before_cut()
            except Exception:
                pass
        if not self.copy(apply_transform=self.transform_on_cut):
            return False
        try:
            if isinstance(self.target, tk.Text):
                undo_on = _is_undo_enabled(self.target)
                if undo_on:
                    self.target.edit_separator()
                self.target.delete("sel.first", "sel.last")
                if undo_on:
                    self.target.edit_separator()
            elif isinstance(self.target, tk.Entry):
                self.target.delete("sel.first", "sel.last")
            else:
                return False
        except Exception:
            return False
        self._notify_modified()
        return True

    def paste(self) -> bool:
        if not is_editable_widget(self.target):
            return False
        try:
            clip = self.target.clipboard_get()
        except Exception:
            return False
        if not isinstance(clip, str) or clip == "":
            return False

        _deactivate_placeholder_if_needed(self.widget, self.target)
        if callable(self.before_paste):
            try:
                self.before_paste()
            except Exception:
                pass

        try:
            if isinstance(self.target, tk.Text):
                normalized = clip.replace("\r\n", "\n").replace("\r", "\n")
                undo_on = _is_undo_enabled(self.target)
                old_auto = False
                if undo_on:
                    try:
                        old_auto = bool(int(self.target.cget("autoseparators")))
                    except Exception:
                        old_auto = True
                    if old_auto:
                        self.target.configure(autoseparators=False)
                    self.target.edit_separator()
                try:
                    if self.target.tag_ranges("sel"):
                        self.target.delete("sel.first", "sel.last")
                    self.target.insert("insert", normalized)
                    self.target.see("insert")
                finally:
                    if undo_on:
                        self.target.edit_separator()
                        if old_auto:
                            self.target.configure(autoseparators=True)
            elif isinstance(self.target, tk.Entry):
                # 1 行入力欄（API キー等）では改行混入による認証エラーを防ぐため改行を除去
                single_line = clip.replace("\r\n", "").replace("\r", "").replace("\n", "")
                if not single_line:
                    return False
                if self.target.selection_present():
                    self.target.delete("sel.first", "sel.last")
                self.target.insert("insert", single_line)
            else:
                return False
        except Exception:
            return False

        self._notify_modified()
        return True

    def select_all(self) -> bool:
        if is_placeholder_active(self.widget):
            return False
        try:
            if isinstance(self.target, tk.Text):
                self.target.tag_remove("sel", "1.0", "end")
                self.target.tag_add("sel", "1.0", "end-1c")
                self.target.mark_set("insert", "end-1c")
                self.target.see("insert")
                return True
            if isinstance(self.target, tk.Entry):
                self.target.selection_range(0, "end")
                self.target.icursor("end")
                return True
        except Exception:
            return False
        return False

    def undo(self) -> bool:
        if not is_editable_widget(self.target) or not _is_undo_enabled(self.target):
            return False
        try:
            self.target.edit_undo()
        except tk.TclError:
            return False
        except Exception:
            return False
        self._notify_modified()
        return True

    def redo(self) -> bool:
        if not is_editable_widget(self.target) or not _is_undo_enabled(self.target):
            return False
        try:
            self.target.edit_redo()
        except tk.TclError:
            return False
        except Exception:
            return False
        self._notify_modified()
        return True

    def _resolve_shortcut_action(self, event: Any) -> Optional[str]:
        state = int(getattr(event, "state", 0) or 0)
        if not (state & _CTRL_MASK):
            return None
        if state & _ALT_MASKS:
            return None

        shift = bool(state & _SHIFT_MASK)
        keycode = int(getattr(event, "keycode", 0) or 0)
        keysym = str(getattr(event, "keysym", "") or "").lower()

        if keycode == VK_C or keysym == "c":
            return "copy"
        if keycode == VK_X or keysym == "x":
            return "cut"
        if keycode == VK_V or keysym == "v":
            return "paste"
        if keycode == VK_A or keysym == "a":
            return "select_all"
        if keycode == VK_Z or keysym == "z":
            return "redo" if shift else "undo"
        if keycode == VK_Y or keysym == "y":
            return "redo"
        return None

    def _on_key_press(self, event: Any) -> Optional[str]:
        action = self._resolve_shortcut_action(event)
        if action is None:
            return None

        if action == "copy":
            self.copy()
            return "break"
        if action == "cut":
            self.cut()
            return "break"
        if action == "paste":
            self.paste()
            return "break"
        if action == "select_all":
            self.select_all()
            return "break"
        if action == "undo":
            self.undo()
            return "break"
        if action == "redo":
            self.redo()
            return "break"
        return None

    def _build_context_menu(self) -> tk.Menu:
        if self._context_menu is not None:
            try:
                self._context_menu.destroy()
            except Exception:
                pass
            self._context_menu = None

        bg = ui_theme.resolve_color(ui_theme.BG_SURFACE)
        fg = ui_theme.resolve_color(ui_theme.TEXT_PRIMARY)
        active_bg = ui_theme.resolve_color(ui_theme.BG_HOVER_LIGHT)
        disabled_fg = ui_theme.resolve_color(ui_theme.TEXT_DISABLED)

        menu = tk.Menu(
            self.target,
            tearoff=0,
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=fg,
            disabledforeground=disabled_fg,
            relief="solid",
            bd=1,
        )

        editable = is_editable_widget(self.target)
        masked = is_masked_secret_widget(self.widget, self.target, allow_copy=self.allow_copy)
        has_sel = self._has_selection()
        has_clip = self._has_clipboard_text()
        has_text = self._has_any_text()
        undo_on = _is_undo_enabled(self.target)

        if isinstance(self.target, tk.Text) and undo_on:
            menu.add_command(
                label="元に戻す (Ctrl+Z)",
                command=self.undo,
                state="normal" if editable else "disabled",
            )
            menu.add_command(
                label="やり直し (Ctrl+Y)",
                command=self.redo,
                state="normal" if editable else "disabled",
            )
            menu.add_separator()

        menu.add_command(
            label="切り取り (Ctrl+X)",
            command=self.cut,
            state="normal" if (editable and has_sel and not masked) else "disabled",
        )
        menu.add_command(
            label="コピー (Ctrl+C)",
            command=self.copy,
            state="normal" if (has_sel and not masked) else "disabled",
        )
        menu.add_command(
            label="貼り付け (Ctrl+V)",
            command=self.paste,
            state="normal" if (editable and has_clip) else "disabled",
        )
        menu.add_separator()
        menu.add_command(
            label="すべて選択 (Ctrl+A)",
            command=self.select_all,
            state="normal" if has_text else "disabled",
        )

        self._context_menu = menu
        return menu

    def _on_right_click(self, event: Any) -> str:
        try:
            if is_editable_widget(self.target):
                self.target.focus_set()
        except Exception:
            pass
        try:
            menu = self._build_context_menu()
            menu.tk_popup(int(event.x_root), int(event.y_root))
        finally:
            try:
                if self._context_menu is not None:
                    self._context_menu.grab_release()
            except Exception:
                pass
        return "break"


def setup_text_editing(
    widget: Any,
    *,
    allow_copy: bool = True,
    enable_undo: Optional[bool] = None,
    enable_context_menu: bool = True,
    copy_transform: Optional[Callable[[str], str]] = None,
    transform_on_cut: bool = False,
    before_cut: Optional[Callable[[], None]] = None,
    before_paste: Optional[Callable[[], None]] = None,
    on_text_modified: Optional[Callable[[], None]] = None,
) -> Optional[TextEditingController]:
    """対象ウィジェットへ日本語 IME ON 対応ショートカットおよび右クリックメニューを付与する（冪等）。"""
    target = resolve_inner_text_widget(widget)
    if target is None:
        return None

    existing = getattr(target, "_mesa_text_edit_controller", None)
    if isinstance(existing, TextEditingController):
        existing.allow_copy = bool(allow_copy)
        existing.transform_on_cut = bool(transform_on_cut)
        if copy_transform is not None:
            existing.copy_transform = copy_transform
        if before_cut is not None:
            existing.before_cut = before_cut
        if before_paste is not None:
            existing.before_paste = before_paste
        if on_text_modified is not None:
            existing.on_text_modified = on_text_modified
        if isinstance(target, tk.Text) and enable_undo:
            try:
                target.configure(undo=True, autoseparators=True, maxundo=100)
            except Exception:
                pass
        return existing

    ctrl = TextEditingController(
        widget,
        allow_copy=allow_copy,
        enable_undo=enable_undo,
        enable_context_menu=enable_context_menu,
        copy_transform=copy_transform,
        transform_on_cut=transform_on_cut,
        before_cut=before_cut,
        before_paste=before_paste,
        on_text_modified=on_text_modified,
    )
    try:
        setattr(target, "_mesa_text_edit_controller", ctrl)
    except Exception:
        pass
    return ctrl
