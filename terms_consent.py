"""
MeSA Open Beta 初回利用規約同意モジュール（OB-DOC-01 / OB-UI-02）。

- 起動時の利用規約全文（冒頭の重要ポイント含む）提示と能動的同意チェック
- 規約テキスト（docs/USER_TERMS_AND_DISCLAIMER.md）のアプリ内 Markdown 整形表示
- 同意拒否／ウィンドウ閉鎖／設定保存失敗時の Fail-Closed 制御
"""

import os
import re
from typing import Optional
import customtkinter as ctk

from app_paths import get_app_icon_path, get_asset_path
from config_manager import CURRENT_TERMS_DISPLAY_NAME, CURRENT_TERMS_VERSION
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"
TERMS_DOC_RELATIVE_PATH = "docs/USER_TERMS_AND_DISCLAIMER.md"


def load_full_terms_text(terms_path: Optional[str] = None) -> tuple[str, Optional[str]]:
    """
    利用規約全文ファイル（docs/USER_TERMS_AND_DISCLAIMER.md）を読み込む。
    戻り値: (本文テキスト, 読み込んだファイルパスまたはNone)
    """
    if terms_path:
        cand = terms_path
    else:
        cand_path = get_asset_path(TERMS_DOC_RELATIVE_PATH)
        cand = str(cand_path)

    if cand and os.path.isfile(cand):
        try:
            with open(cand, "r", encoding="utf-8-sig") as f:
                return f.read(), cand
        except Exception as e:
            return (
                f"利用規約ファイル（{TERMS_DOC_RELATIVE_PATH}）の読み込み中にエラーが発生しました。\n"
                f"エラー種別: {type(e).__name__}",
                None,
            )

    return (
        f"利用規約ファイル（{TERMS_DOC_RELATIVE_PATH}）が見つかりませんでした。\n"
        "配布フォルダ内の docs/USER_TERMS_AND_DISCLAIMER.md をご確認ください。",
        None,
    )


def _clamp_dialog_size(win: ctk.CTkToplevel, width: int, height: int) -> tuple[int, int]:
    """小型画面・高 DPI 環境で下部ボタンがタスクバー裏へ隠れないようサイズをクランプする。"""
    try:
        sw = int(win.winfo_screenwidth() or width)
        sh = int(win.winfo_screenheight() or height)
    except Exception:
        return width, height
    eff_w = min(width, max(480, sw - 40)) if sw > 0 else width
    eff_h = min(height, max(360, sh - 72)) if sh > 0 else height
    return eff_w, eff_h


def _center_toplevel(win: ctk.CTkToplevel, width: int, height: int, parent=None) -> tuple[int, int]:
    """画面または親ウィンドウ中央にダイアログを配置する（画面サイズ上限クランプ付き）。"""
    try:
        win.update_idletasks()
        eff_w, eff_h = _clamp_dialog_size(win, width, height)
        if parent is not None and parent.winfo_exists() and parent.winfo_viewable():
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            sw = int(win.winfo_screenwidth() or eff_w)
            sh = int(win.winfo_screenheight() or eff_h)
            x = max(0, min(px + max(0, (pw - eff_w) // 2), max(0, sw - eff_w)))
            y = max(0, min(py + max(0, (ph - eff_h) // 2), max(0, sh - eff_h - 40)))
        else:
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            x = max(0, (sw - eff_w) // 2)
            y = max(0, (sh - eff_h) // 2)
        win.geometry(f"{eff_w}x{eff_h}+{x}+{y}")
        return eff_w, eff_h
    except Exception:
        win.geometry(f"{width}x{height}")
        return width, height


_INLINE_MD_RE = re.compile(r'(\[[^\]]+\]\([^)]+\)|\*\*.+?\*\*|`[^`]+`|<br\s*/?>)')
_TABLE_SEP_RE = re.compile(r'^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$')
_ORDERED_LIST_RE = re.compile(r'^\d+\.\s+')


def _insert_inline_markdown(
    inner,
    text: str,
    base_tag: str,
    extra_tags: tuple[str, ...] = (),
) -> None:
    """インライン Markdown ([text](url), **bold**, `code`, <br>) をタグ付きで挿入する。"""
    pos = 0
    base_tuple = (base_tag,) + extra_tags
    for m in _INLINE_MD_RE.finditer(text):
        if m.start() > pos:
            inner.insert("end", text[pos:m.start()], base_tuple)
        tok = m.group(0)
        if tok.startswith("["):
            close_b = tok.find("](")
            label = tok[1:close_b] if close_b != -1 else tok
            if label.startswith("`") and label.endswith("`") and len(label) >= 2:
                label = label[1:-1]
            inner.insert("end", label, base_tuple + ("inline_link",))
        elif tok.startswith("**") and tok.endswith("**"):
            _insert_inline_markdown(inner, tok[2:-2], base_tag, extra_tags + ("inline_bold",))
        elif tok.startswith("`") and tok.endswith("`"):
            inner.insert("end", tok[1:-1].replace("\\*", "*"), base_tuple + ("inline_code",))
        else:
            inner.insert("end", "\n", base_tuple)
        pos = m.end()
    if pos < len(text):
        inner.insert("end", text[pos:], base_tuple)


def render_markdown_to_textbox(textbox: ctk.CTkTextbox, md_text: str) -> None:
    """Markdown テキストの見出し・強調・引用・箇条書き・表を視覚的に整形して CTkTextbox に挿入する。"""
    inner = getattr(textbox, "_textbox", None)
    if inner is None:
        textbox.insert("1.0", md_text)
        return

    inner.tag_config(
        "h1",
        font=(DEFAULT_JP_FONT, 16, "bold"),
        foreground=ui_theme.resolve_color(ui_theme.MD_H1_FG),
        spacing1=4,
        spacing3=6,
        lmargin1=8,
        rmargin=8,
    )
    inner.tag_config(
        "h2",
        font=(DEFAULT_JP_FONT, 14, "bold"),
        foreground=ui_theme.resolve_color(ui_theme.MD_H2_FG),
        background=ui_theme.resolve_color(ui_theme.TINT_BLUE_BG),
        spacing1=14,
        spacing3=6,
        lmargin1=8,
        lmargin2=8,
        rmargin=8,
    )
    inner.tag_config(
        "h3",
        font=(DEFAULT_JP_FONT, 13, "bold"),
        foreground=ui_theme.resolve_color(ui_theme.MD_H3_FG),
        spacing1=9,
        spacing3=3,
        lmargin1=10,
        lmargin2=10,
        rmargin=8,
    )
    inner.tag_config(
        "body",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_BODY_FG),
        spacing2=3,
        spacing3=3,
        lmargin1=10,
        lmargin2=10,
        rmargin=10,
    )
    inner.tag_config(
        "ol_item",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_BODY_FG),
        spacing1=4,
        spacing2=3,
        spacing3=2,
        lmargin1=10,
        lmargin2=24,
        rmargin=10,
    )
    inner.tag_config(
        "list_1",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_BODY_FG),
        spacing2=3,
        spacing3=3,
        lmargin1=16,
        lmargin2=28,
        rmargin=10,
    )
    inner.tag_config(
        "list_2",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_BODY_FG),
        spacing2=3,
        spacing3=3,
        lmargin1=28,
        lmargin2=40,
        rmargin=10,
    )
    inner.tag_config(
        "quote_info",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_QUOTE_FG),
        background=ui_theme.resolve_color(ui_theme.TINT_BLUE_LIGHT_BG),
        spacing2=3,
        spacing3=3,
        lmargin1=14,
        lmargin2=14,
        rmargin=12,
    )
    inner.tag_config(
        "quote_warn",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_QUOTE_WARN_FG),
        background=ui_theme.resolve_color(ui_theme.MD_QUOTE_WARN_BG),
        spacing2=3,
        spacing3=3,
        lmargin1=14,
        lmargin2=14,
        rmargin=12,
    )
    inner.tag_config(
        "rule",
        font=(DEFAULT_JP_FONT, 9),
        foreground=ui_theme.resolve_color(ui_theme.MD_HR_FG),
        spacing1=4,
        spacing3=4,
        lmargin1=8,
        rmargin=8,
    )
    inner.tag_config(
        "table_hdr",
        font=(DEFAULT_JP_FONT, 12, "bold"),
        foreground=ui_theme.resolve_color(ui_theme.TINT_BLUE_LIGHT_TEXT),
        background=ui_theme.resolve_color(ui_theme.TINT_BLUE_LIGHT_BG),
        spacing1=6,
        spacing3=3,
        lmargin1=10,
        lmargin2=10,
        rmargin=10,
    )
    inner.tag_config(
        "table_row",
        font=(DEFAULT_JP_FONT, 12),
        foreground=ui_theme.resolve_color(ui_theme.MD_BODY_FG),
        spacing2=3,
        spacing3=5,
        lmargin1=14,
        lmargin2=26,
        rmargin=10,
    )

    # インライン修飾（段落タグより後に定義して優先適用）
    inner.tag_config("inline_bold", font=(DEFAULT_JP_FONT, 12, "bold"))
    inner.tag_config(
        "inline_code",
        font=("Consolas", 11),
        foreground=ui_theme.resolve_color(ui_theme.MD_CODE_FG),
        background=ui_theme.resolve_color(ui_theme.MD_CODE_BG),
    )
    inner.tag_config(
        "inline_link",
        font=(DEFAULT_JP_FONT, 12, "underline"),
        foreground=ui_theme.resolve_color(ui_theme.MD_LINK_FG),
    )

    lines = md_text.splitlines()
    quote_mode = "quote_info"
    in_table = False

    for idx, line in enumerate(lines):
        stripped = line.strip()

        if not stripped:
            in_table = False
            quote_mode = "quote_info"
            inner.insert("end", "\n", ("body",))
            continue

        if stripped == "---":
            in_table = False
            inner.insert("end", "―" * 56 + "\n", ("rule",))
            continue

        # 表（Markdown table）
        if stripped.startswith("|") and "|" in stripped[1:]:
            if _TABLE_SEP_RE.match(stripped):
                continue
            cells = [re.sub(r"<br\s*/?>", " / ", c.strip()) for c in stripped.strip("|").split("|")]
            if not in_table:
                in_table = True
                _insert_inline_markdown(inner, "【" + " ｜ ".join(cells) + "】", "table_hdr")
                inner.insert("end", "\n", ("table_hdr",))
            else:
                if len(cells) >= 2:
                    row_line = f"・{cells[0]}: " + " ／ ".join(cells[1:])
                else:
                    row_line = "・" + " ／ ".join(cells)
                _insert_inline_markdown(inner, row_line, "table_row")
                inner.insert("end", "\n", ("table_row",))
            continue
        in_table = False

        # 見出し（改行までタグに含めて帯を横幅いっぱいに揃える）
        if stripped.startswith("### "):
            _insert_inline_markdown(inner, "▸ " + stripped[4:].strip(), "h3")
            inner.insert("end", "\n", ("h3",))
            continue
        if stripped.startswith("## "):
            _insert_inline_markdown(inner, "▌ " + stripped[3:].strip(), "h2")
            inner.insert("end", "\n", ("h2",))
            continue
        if stripped.startswith("# "):
            _insert_inline_markdown(inner, stripped[2:].strip(), "h1")
            inner.insert("end", "\n", ("h1",))
            continue

        # 引用・コールアウト (> [!IMPORTANT] 等)
        if stripped.startswith(">"):
            q_body = stripped[1:].strip()
            if q_body in ("[!IMPORTANT]", "[!WARNING]", "[!NOTE]"):
                quote_mode = "quote_warn" if q_body == "[!WARNING]" else "quote_info"
                next_line = lines[idx + 1].strip() if idx + 1 < len(lines) else ""
                next_q = next_line[1:].strip() if next_line.startswith(">") else ""
                # 直後の行が既に「【...】」見出しで始まっている場合は見出し行の重複出力を抑止
                if next_q.startswith("**【") or next_q.startswith("【"):
                    continue
                label_map = {
                    "[!IMPORTANT]": "【重要】\n",
                    "[!WARNING]": "【重要注意】\n",
                    "[!NOTE]": "【補足】\n",
                }
                inner.insert("end", label_map[q_body], (quote_mode, "inline_bold"))
                continue
            _insert_inline_markdown(inner, q_body, quote_mode)
            inner.insert("end", "\n", (quote_mode,))
            continue
        quote_mode = "quote_info"

        # ネストした箇条書き
        indent_len = len(line) - len(line.lstrip(" "))
        if stripped.startswith("- "):
            item_text = stripped[2:].strip()
            if indent_len >= 2:
                _insert_inline_markdown(inner, "◦ " + item_text, "list_2")
                inner.insert("end", "\n", ("list_2",))
            else:
                _insert_inline_markdown(inner, "・" + item_text, "list_1")
                inner.insert("end", "\n", ("list_1",))
            continue

        # 番号付き項目
        if _ORDERED_LIST_RE.match(stripped):
            _insert_inline_markdown(inner, stripped, "ol_item")
            inner.insert("end", "\n", ("ol_item",))
            continue

        # 番号付き項目の継続行（インデントあり）
        if indent_len >= 2:
            _insert_inline_markdown(inner, stripped, "list_1")
            inner.insert("end", "\n", ("list_1",))
            continue

        # 通常段落
        _insert_inline_markdown(inner, stripped, "body")
        inner.insert("end", "\n", ("body",))


class TermsViewerDialog(ctk.CTkToplevel):
    """利用規約全文を単体ウィンドウで閲覧するための互換ビューア。"""

    def __init__(
        self,
        parent=None,
        title: str = f"MeSA 利用規約・免責事項 全文（{CURRENT_TERMS_DISPLAY_NAME}）",
        terms_text: Optional[str] = None,
        terms_path: Optional[str] = None,
    ):
        super().__init__(parent)
        self.parent = parent
        self.title(title)
        self.configure(fg_color=ui_theme.BG_SURFACE_ALT)
        self.resizable(True, True)
        self.minsize(640, 480)

        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        if parent is not None:
            try:
                if parent.winfo_exists() and parent.winfo_viewable():
                    self.transient(parent)
            except Exception:
                pass

        if terms_text is None:
            body_text, resolved_path = load_full_terms_text(terms_path=terms_path)
        else:
            body_text, resolved_path = terms_text, terms_path

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, fg_color=ui_theme.BG_SURFACE, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            header,
            text=f"📜 MeSA 利用規約・免責事項（全文）— {CURRENT_TERMS_DISPLAY_NAME}",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=14, weight="bold"),
            text_color=ui_theme.TEXT_INFO,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(12, 4))

        sub_info = (
            f"参照元: {os.path.basename(resolved_path)} ({CURRENT_TERMS_VERSION})"
            if resolved_path
            else f"版数識別子: {CURRENT_TERMS_VERSION}"
        )
        ctk.CTkLabel(
            header,
            text=sub_info,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            text_color=ui_theme.TEXT_SECONDARY,
            anchor="w",
        ).pack(fill="x", padx=16, pady=(0, 8))

        self.textbox = ctk.CTkTextbox(
            self,
            wrap="char",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_HEADING,
            border_color=ui_theme.BORDER_DEFAULT,
            border_width=1,
            corner_radius=6,
        )
        self.textbox.grid(row=1, column=0, sticky="nsew", padx=16, pady=(8, 8))
        render_markdown_to_textbox(self.textbox, body_text)
        self.textbox.configure(state="disabled")

        btn_bar = ctk.CTkFrame(self, fg_color="transparent")
        btn_bar.grid(row=2, column=0, sticky="ew", padx=16, pady=(4, 14))
        ctk.CTkButton(
            btn_bar,
            text="閉じる",
            width=120,
            height=34,
            fg_color=ui_theme.BTN_PRIMARY_DARK_BG,
            hover_color=ui_theme.BTN_PRIMARY_DARK_HOVER,
            text_color=ui_theme.BTN_PRIMARY_TEXT,
            border_color=ui_theme.BTN_PRIMARY_BORDER,
            border_width=1,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
            command=self._on_close,
        ).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        eff_w, eff_h = _center_toplevel(self, 800, 660, parent=parent)
        self.minsize(min(640, eff_w), min(480, eff_h))

        self._parent_had_grab = False
        try:
            prev_grab = self.grab_current()
            self._parent_had_grab = (prev_grab is not None and prev_grab is parent)
        except Exception:
            self._parent_had_grab = False

        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except Exception:
            pass

    def _on_close(self):
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
        if self.parent is not None:
            try:
                if self.parent.winfo_exists():
                    self.parent.lift()
                    self.parent.focus_force()
                    if self._parent_had_grab:
                        self.parent.grab_set()
            except Exception:
                pass


class TermsConsentDialog(ctk.CTkToplevel):
    """
    初回起動時・規約改訂時の 1 画面完結同意ダイアログ（冒頭に重要ポイント＋全文表示）、
    および通常利用時の再確認ダイアログ。
    """

    def __init__(
        self,
        parent=None,
        reason: str = "missing",
        existing_consent: Optional[dict] = None,
        view_only: bool = False,
        terms_path: Optional[str] = None,
    ):
        super().__init__(parent)
        self.parent = parent
        self.reason = reason
        self.existing_consent = existing_consent if isinstance(existing_consent, dict) else None
        self.view_only = view_only
        self.terms_path = terms_path
        self.accepted = False

        if view_only:
            self.title(f"利用規約・免責事項の確認 — {CURRENT_TERMS_DISPLAY_NAME}")
        elif reason == "version_mismatch":
            self.title(f"利用規約改訂のお知らせ（再同意）— {CURRENT_TERMS_DISPLAY_NAME}")
        else:
            self.title(f"MeSA 利用規約および免責事項 — {CURRENT_TERMS_DISPLAY_NAME}")

        self.configure(fg_color=ui_theme.BG_SURFACE_ALT)
        self.resizable(True, True)
        self.minsize(680, 580)

        icon_path = get_app_icon_path()
        if icon_path:
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        if parent is not None:
            try:
                if parent.winfo_exists() and parent.winfo_viewable():
                    self.transient(parent)
            except Exception:
                pass

        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # 1. 上部見出し
        hdr_frame = ctk.CTkFrame(self, fg_color=ui_theme.BG_SURFACE, corner_radius=0)
        hdr_frame.grid(row=0, column=0, sticky="ew")

        title_text = (
            f"📜 MeSA 利用規約および免責事項（{CURRENT_TERMS_DISPLAY_NAME}）"
            if view_only
            else f"📋 MeSA ご利用前の利用規約確認（{CURRENT_TERMS_DISPLAY_NAME}）"
        )
        ctk.CTkLabel(
            hdr_frame,
            text=title_text,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=15, weight="bold"),
            text_color=ui_theme.TEXT_INFO,
            anchor="w",
        ).pack(fill="x", padx=20, pady=(12, 2))

        lead_text = (
            "現在適用されている Open Beta 利用規約全文です（冒頭に重要ポイントを掲載しています）。"
            if view_only
            else "本アプリをご利用になる前に、冒頭の重要ポイントおよび第1条以降の利用規約全文をご確認のうえ同意してください。"
        )
        ctk.CTkLabel(
            hdr_frame,
            text=lead_text,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            text_color=ui_theme.TEXT_SUBTITLE,
            anchor="w",
            wraplength=740,
            justify="left",
        ).pack(fill="x", padx=20, pady=(0, 10))

        # 2. 利用規約全文の読み込み（Fail-Closed 判定のためバナー生成前に実施）
        body_text, resolved_path = load_full_terms_text(terms_path=self.terms_path)
        self.terms_source_path = resolved_path
        self._terms_unavailable = (not view_only) and (resolved_path is None)

        # 3. 状況バナー（該当する場合のみ生成・配置し、通常初回起動時の不要な空白を防ぐ）
        banner_spec = None
        if self._terms_unavailable:
            banner_spec = (
                "⚠️ 利用規約ファイル（docs/USER_TERMS_AND_DISCLAIMER.md）を確認できないため、同意操作を無効化しています。"
                "配布フォルダの内容をご確認のうえ、必要に応じてアプリを再展開してください。",
                ui_theme.MD_QUOTE_WARN_BG,
                ui_theme.TINT_RED_BORDER,
                ui_theme.MD_QUOTE_WARN_FG,
            )
        elif view_only:
            if self.existing_consent and self.existing_consent.get("accepted"):
                ver = self.existing_consent.get("version", CURRENT_TERMS_VERSION)
                at = self.existing_consent.get("accepted_at", "不明")
                banner_spec = (
                    f"✓ 同意済み ｜ 同意版数: {ver} ｜ 同意日時: {at}",
                    ui_theme.ENV_PROD_BADGE_BG,
                    ui_theme.ENV_PROD_BANNER_BORDER,
                    ui_theme.ENV_PROD_BADGE_TEXT,
                )
            else:
                banner_spec = (
                    f"現行規約版数: {CURRENT_TERMS_DISPLAY_NAME} ({CURRENT_TERMS_VERSION})",
                    ui_theme.TINT_BLUE_BG,
                    ui_theme.TINT_BLUE_BORDER,
                    ui_theme.TINT_BLUE_TEXT,
                )
        elif reason == "version_mismatch":
            old_ver = self.existing_consent.get("version", "旧版") if self.existing_consent else "旧版"
            banner_spec = (
                f"⚠️ 利用規約が改訂されました（前回同意版数: {old_ver} → 現行: {CURRENT_TERMS_VERSION}）。"
                "継続してご利用いただくには、新しい内容をご確認のうえ再同意が必要です。",
                ui_theme.ENV_TEST_BADGE_BG,
                ui_theme.ENV_TEST_BANNER_BORDER,
                ui_theme.ENV_TEST_BADGE_TEXT,
            )
        elif reason in ("invalid", "not_accepted"):
            banner_spec = (
                "⚠️ 前回の有効な同意記録が確認できなかったため、改めてご利用条件の確認をお願いいたします。",
                ui_theme.ENV_TEST_BADGE_BG,
                ui_theme.ENV_TEST_BANNER_BORDER,
                ui_theme.ENV_TEST_BADGE_TEXT,
            )

        self.banner_frame = None
        if banner_spec is not None:
            self.banner_frame = ctk.CTkFrame(self, fg_color="transparent", height=1)
            self.banner_frame.grid(row=1, column=0, sticky="ew", padx=20, pady=(10, 0))
            self._build_banner(self.banner_frame, *banner_spec)

        # 4. 利用規約全文（冒頭重要ポイント＋第1条〜第11条を1画面で直接表示）
        self.summary_box = ctk.CTkTextbox(
            self,
            wrap="char",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_HEADING,
            border_color=ui_theme.BORDER_DEFAULT,
            border_width=1,
            corner_radius=6,
        )
        self.summary_box.grid(row=2, column=0, sticky="nsew", padx=20, pady=(10, 8))
        render_markdown_to_textbox(self.summary_box, body_text)
        self.summary_box.configure(state="disabled")

        # 4. 同意チェック & 操作ボタン
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=20, pady=(2, 16))
        footer.grid_columnconfigure(0, weight=1)

        if view_only:
            btn_row = ctk.CTkFrame(footer, fg_color="transparent")
            btn_row.grid(row=0, column=0, sticky="ew", pady=(4, 0))
            doc_caption = (
                f"参照元: {os.path.basename(resolved_path)} ({CURRENT_TERMS_VERSION})"
                if resolved_path
                else f"規約版数ID: {CURRENT_TERMS_VERSION}"
            )
            ctk.CTkLabel(
                btn_row,
                text=doc_caption,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
                text_color=ui_theme.TEXT_MUTED,
            ).pack(side="left")
            ctk.CTkButton(
                btn_row,
                text="閉じる",
                width=130,
                height=38,
                fg_color=ui_theme.BTN_PRIMARY_DARK_BG,
                hover_color=ui_theme.BTN_PRIMARY_DARK_HOVER,
                text_color=ui_theme.BTN_PRIMARY_TEXT,
                border_color=ui_theme.BTN_PRIMARY_BORDER,
                border_width=1,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
                command=self._on_close_only,
            ).pack(side="right")
        else:
            self.chk_var = ctk.BooleanVar(value=False)
            self.chk_agree = ctk.CTkCheckBox(
                footer,
                text=f"上記の重要ポイントおよび利用規約全文（{CURRENT_TERMS_DISPLAY_NAME}）を確認し、内容に同意します",
                variable=self.chk_var,
                command=self._on_toggle_agree,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
                text_color=ui_theme.TEXT_MUTED if self._terms_unavailable else ui_theme.TEXT_HEADING,
                fg_color=ui_theme.ACCENT_SUCCESS,
                hover_color=ui_theme.ACCENT_SUCCESS_HOVER,
                state="disabled" if self._terms_unavailable else "normal",
            )
            self.chk_agree.grid(row=0, column=0, sticky="w", pady=(2, 12))

            btn_row = ctk.CTkFrame(footer, fg_color="transparent")
            btn_row.grid(row=1, column=0, sticky="ew")

            self.btn_decline = ctk.CTkButton(
                btn_row,
                text="同意しない（終了）",
                width=165,
                height=40,
                fg_color=ui_theme.BG_SURFACE_SUBTLE,
                hover_color=ui_theme.BG_HOVER_NEUTRAL,
                text_color=ui_theme.TEXT_SUBTITLE,
                border_color=ui_theme.BORDER_DEFAULT,
                border_width=1,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
                command=self._on_decline,
            )
            self.btn_decline.pack(side="left")

            self.btn_accept = ctk.CTkButton(
                btn_row,
                text="同意して利用を開始する",
                width=210,
                height=40,
                fg_color=ui_theme.BTN_SUCCESS_BG,
                hover_color=ui_theme.BTN_SUCCESS_HOVER,
                text_color=ui_theme.BTN_SUCCESS_TEXT,
                border_color=ui_theme.BTN_SUCCESS_BORDER,
                border_width=1,
                font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
                state="disabled",
                command=self._on_accept,
            )
            self.btn_accept.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_close_only if view_only else self._on_decline)
        eff_w, eff_h = _center_toplevel(self, 800, 680, parent=parent)
        self.minsize(min(680, eff_w), min(580, eff_h))

        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except Exception:
            pass

    def _build_banner(self, container, text: str, bg: ui_theme.ColorToken, border: ui_theme.ColorToken, fg: ui_theme.ColorToken) -> None:
        box = ctk.CTkFrame(container, fg_color=bg, border_color=border, border_width=1, corner_radius=6)
        box.pack(fill="x", pady=(0, 2))
        ctk.CTkLabel(
            box,
            text=text,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=fg,
            anchor="w",
            justify="left",
            wraplength=730,
        ).pack(fill="x", padx=12, pady=8)

    def _on_toggle_agree(self) -> None:
        if getattr(self, "_terms_unavailable", False):
            if hasattr(self, "chk_var"):
                self.chk_var.set(False)
            if hasattr(self, "btn_accept"):
                self.btn_accept.configure(state="disabled")
            return
        if hasattr(self, "btn_accept"):
            if bool(self.chk_var.get()):
                self.btn_accept.configure(state="normal")
            else:
                self.btn_accept.configure(state="disabled")

    def _on_accept(self) -> None:
        if getattr(self, "_terms_unavailable", False):
            return
        if not bool(self.chk_var.get()):
            return
        self.accepted = True
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def _on_decline(self) -> None:
        self.accepted = False
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def _on_close_only(self) -> None:
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
