"""
MeSA (Medical SOAP Assistant) - CustomTkinter 音声認識補助辞書設定画面
旧版 (v1.0.1-beta) の「📖 音声認識補助辞書設定」画面のレイアウト・機能・操作性を忠実に再現。
完全寛容型ライセンス (非LGPL / Python 3.14) に準拠。

【主要機能】
1. 音声認識補助辞書の有効／無効切り替え (enabled)
2. AIプロンプト用指示文の編集 (instruction)
3. 用語一覧 (terms) の表示・追加・編集・削除 (canonical, readings, category)
4. 重複登録・不正入力の防止とサニタイズ
5. 患者個人情報の登録防止の注意喚起
6. 未保存変更がある場合の安全な破棄確認モーダル
7. 既存 dictionary.json の保護とアトミック保存
"""

import copy
import json
import tkinter as tk
from tkinter import ttk
import ctk_messagebox as messagebox
import customtkinter as ctk

from config_manager import ConfigManager
from app_logger import setup_logger, PrivacySanitizingFilter
from app_paths import get_app_icon_path
from ime_helper import setup_ime_font
from text_edit_helper import setup_text_editing
import ui_theme

DEFAULT_JP_FONT = "Yu Gothic UI"

CATEGORIES = [
    "薬品名",
    "病名・診断名",
    "検査・処置名",
    "医院・施設名",
    "医療用語",
    "その他",
]


class DictionarySettingsDialog(ctk.CTkToplevel):
    def __init__(self, parent=None, config_manager=None, on_settings_saved=None):
        super().__init__(parent)
        self.parent = parent
        self.config_manager = config_manager or ConfigManager()
        self.on_settings_saved = on_settings_saved
        self.logger = setup_logger()

        self.title("📖 音声認識補助辞書設定")
        self.geometry("820x640")
        self.minsize(760, 600)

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

        # 辞書データの読み込み
        try:
            raw_dict = self.config_manager.load_dictionary()
            self.dict_enabled = bool(raw_dict.get("enabled", True))
            self.dict_instruction = str(
                raw_dict.get("instruction", ConfigManager.DEFAULT_DICT_INSTRUCTION)
            )
            # ディープコピーで編集中の独立性を担保
            self.terms = copy.deepcopy(raw_dict.get("terms", []))
        except Exception as e:
            # ログには辞書の内容や用語を出力しない
            self.logger.error("Failed to load dictionary settings: loading error")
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
                f"辞書設定ファイル (dictionary.json) の読み込みに失敗しました:\n{safe_err}\n\n※既存のファイル内容は保護されています。",
                parent=parent,
            )
            self.destroy()
            return

        self.configure(fg_color=ui_theme.BG_WINDOW)
        self.initial_json = self._serialize_state(
            self.dict_enabled, self.dict_instruction, self.terms
        )
        self.selected_term_index = -1

        # UI構築
        self._create_widgets()
        self._refresh_terms_table()
        self._apply_enabled_state(self.dict_enabled)

        # 閉じるボタンのインターセプト
        self.protocol("WM_DELETE_WINDOW", self.on_close_requested)

    def _serialize_state(self, enabled: bool, instruction: str, terms: list) -> str:
        """変更比較用の決定論的 JSON 文字列を生成"""
        clean_terms = []
        for t in terms:
            if not isinstance(t, dict):
                continue
            raw_readings = t.get("readings", [])
            readings_iter = raw_readings if isinstance(raw_readings, list) else [raw_readings]
            clean_terms.append({
                "canonical": str(t.get("canonical", "")).strip(),
                "readings": [str(r).strip() for r in readings_iter if str(r).strip()],
                "category": str(t.get("category", "")).strip(),
            })
        state = {
            "enabled": bool(enabled),
            "instruction": str(instruction).strip(),
            "terms": clean_terms,
        }
        return json.dumps(state, sort_keys=True, ensure_ascii=False)

    def _create_widgets(self):
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=16, pady=12)

        # 1. 個人情報保護・プライバシー注意喚起ラベル (最上部)
        lbl_privacy_warning = ctk.CTkLabel(
            container,
            text="⚠️ 注意: 患者氏名・患者ID・個別の診療内容など、患者個人を特定できる情報は辞書に登録しないでください。",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color=ui_theme.TEXT_ERROR,
            anchor="w",
            justify="left",
        )
        lbl_privacy_warning.pack(fill="x", pady=(0, 2))

        lbl_stt_dict_note = ctk.CTkLabel(
            container,
            text="ℹ️ AmiVoice + Amazon Bedrock 利用時は、登録語句と読み方が音声認識時にも動的適用されます（ログ保存なし・サーバー非保存）。",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=10),
            text_color=ui_theme.TEXT_SECONDARY,
            anchor="w",
            justify="left",
        )
        lbl_stt_dict_note.pack(fill="x", pady=(0, 6))

        # 2. AIへの辞書指示プロンプト
        self.lbl_inst_title = ctk.CTkLabel(
            container,
            text="AIへの辞書指示プロンプト（辞書の使い方・注意事項）:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_BODY,
            anchor="w",
        )
        self.lbl_inst_title.pack(fill="x", pady=(0, 2))

        self.text_instruction = ctk.CTkTextbox(
            container,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            border_color=ui_theme.BORDER_MID_GRAY,
            border_width=1,
            corner_radius=3,
            height=78,
            wrap="word",
            undo=True,
        )
        self.text_instruction.pack(fill="x", pady=(0, 8))
        self.text_instruction.insert("1.0", self.dict_instruction)
        try:
            self.text_instruction._textbox.edit_reset()
        except Exception:
            pass
        setup_ime_font(self.text_instruction)
        setup_text_editing(self.text_instruction, enable_undo=True)

        # 3. 最下部フッターボタン行 (side="bottom" で最下部に吸着配置)
        footer = ctk.CTkFrame(container, fg_color="transparent")

        # 左側ボタン: 設定を保存
        self.btn_save_keep = ctk.CTkButton(
            footer,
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
        self.btn_save_keep.pack(side="left")

        # 右側ボタン: 保存して閉じる / 保存せずに閉じる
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
        footer.pack(fill="x", side="bottom", pady=(4, 0))

        # 4. 有効/無効チェックボックス (フッターボタンの直上に配置)
        chk_frame = ctk.CTkFrame(container, fg_color="transparent")
        self.var_dict_enabled = tk.BooleanVar(value=self.dict_enabled)
        self.chk_dict_enabled = ctk.CTkCheckBox(
            chk_frame,
            text="音声認識補助辞書を有効にする（AIプロンプトに辞書情報を付加する）",
            variable=self.var_dict_enabled,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=13, weight="bold"),
            text_color=ui_theme.TEXT_INFO,
            fg_color=ui_theme.ACCENT_PRIMARY,
            hover_color=ui_theme.ACCENT_PRIMARY_HOVER,
            corner_radius=4,
            command=self._on_dict_enabled_toggled,
        )
        self.chk_dict_enabled.pack(side="left")
        chk_frame.pack(fill="x", side="bottom", pady=(6, 4))

        # 5. 中央2ペイン領域 (残余領域を柔軟に expand=True で割り当てる)
        middle_pane = ctk.CTkFrame(container, fg_color="transparent")
        middle_pane.pack(fill="both", expand=True, pady=(0, 4))
        middle_pane.grid_columnconfigure(0, weight=1)  # 左ペイン: 登録済み用語一覧 (左右約50%均等)
        middle_pane.grid_columnconfigure(1, weight=1)  # 右ペイン: 用語の登録・編集 (左右約50%均等)
        middle_pane.grid_rowconfigure(0, weight=1)

        # --- 5-A. 左ペイン: 登録済み用語一覧 ---
        left_pane = ctk.CTkFrame(middle_pane, fg_color="transparent")
        left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=0)

        table_header_frame = ctk.CTkFrame(left_pane, fg_color="transparent")
        table_header_frame.pack(fill="x", pady=(0, 2))

        self.lbl_terms_title = ctk.CTkLabel(
            table_header_frame,
            text="【登録済み用語一覧】",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_terms_title.pack(side="left")

        self.lbl_terms_count = ctk.CTkLabel(
            table_header_frame,
            text=f"登録件数: {len(self.terms)} 件",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            text_color=ui_theme.TEXT_HINT,
        )
        self.lbl_terms_count.pack(side="right")

        # Treeview テーブル (標準 ttk.Treeview; スタイルは ui_theme で統一管理)
        self.table_frame = ctk.CTkFrame(
            left_pane,
            fg_color=ui_theme.BG_INPUT,
            border_color=ui_theme.BORDER_STRONG,
            border_width=2,
            corner_radius=4,
        )
        self.table_frame.pack(fill="both", expand=True)

        ui_theme.apply_ttk_theme()

        tree_scroll = ttk.Scrollbar(self.table_frame, orient="vertical")
        self.tree_terms = ttk.Treeview(
            self.table_frame,
            columns=("canonical", "readings", "category"),
            show="headings",
            selectmode="browse",
            height=6,
            style="DictTree.Treeview",
            yscrollcommand=tree_scroll.set,
        )
        tree_scroll.config(command=self.tree_terms.yview)

        self.tree_terms.heading("canonical", text="語句")
        self.tree_terms.heading("readings", text="よみかた")
        self.tree_terms.heading("category", text="分類")

        self.tree_terms.column("canonical", width=130, minwidth=80, anchor="w")
        self.tree_terms.column("readings", width=160, minwidth=100, anchor="w")
        self.tree_terms.column("category", width=75, minwidth=60, anchor="center")

        tree_scroll.pack(side="right", fill="y", padx=(0, 2), pady=2)
        self.tree_terms.pack(side="left", fill="both", expand=True, padx=(2, 0), pady=2)
        self.tree_terms.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree_terms.bind("<Button-1>", self._on_tree_click)

        # --- 5-B. 右ペイン: 用語の登録・編集フォーム ---
        self.form_frame = ctk.CTkFrame(
            middle_pane,
            fg_color=ui_theme.BG_SURFACE_SUBTLE,
            border_color=ui_theme.BORDER_STRONG,
            border_width=1,
            corner_radius=4,
        )
        self.form_frame.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=0)
        self.form_frame.grid_columnconfigure(0, weight=1)
        self.form_frame.grid_columnconfigure(1, weight=1)

        self.lbl_form_title = ctk.CTkLabel(
            self.form_frame,
            text="【用語の登録・編集】",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            text_color=ui_theme.TEXT_LABEL_DIM,
            anchor="w",
        )
        self.lbl_form_title.grid(row=0, column=0, columnspan=2, padx=12, pady=(8, 4), sticky="w")

        # 語句 (正式名称)
        self.lbl_field_canonical = ctk.CTkLabel(
            self.form_frame,
            text="語句 (正式名称):",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_field_canonical.grid(row=1, column=0, columnspan=2, padx=12, pady=(4, 1), sticky="w")

        self.entry_canonical = ctk.CTkEntry(
            self.form_frame,
            placeholder_text="例: ロキソニン錠、第一病院",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            height=28,
        )
        self.entry_canonical.grid(row=2, column=0, columnspan=2, padx=12, pady=(0, 4), sticky="ew")
        setup_ime_font(self.entry_canonical)
        setup_text_editing(self.entry_canonical)

        # よみかた (ひらがな)
        self.lbl_field_readings = ctk.CTkLabel(
            self.form_frame,
            text="よみかた (ひらがな):",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_field_readings.grid(row=3, column=0, columnspan=2, padx=12, pady=(4, 1), sticky="w")

        self.entry_readings = ctk.CTkEntry(
            self.form_frame,
            placeholder_text="例: ろきそにんじょう (カンマ区切り可)",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            height=28,
        )
        self.entry_readings.grid(row=4, column=0, columnspan=2, padx=12, pady=(0, 4), sticky="ew")
        setup_ime_font(self.entry_readings)
        setup_text_editing(self.entry_readings)

        # 分類
        self.lbl_field_category = ctk.CTkLabel(
            self.form_frame,
            text="分類:",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            text_color=ui_theme.TEXT_PRIMARY,
            anchor="w",
        )
        self.lbl_field_category.grid(row=5, column=0, columnspan=2, padx=12, pady=(4, 1), sticky="w")

        self.combo_category = ctk.CTkComboBox(
            self.form_frame,
            values=CATEGORIES,
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12),
            fg_color=ui_theme.BG_INPUT,
            text_color=ui_theme.TEXT_PRIMARY,
            height=28,
        )
        self.combo_category.set("薬品名")
        self.combo_category.grid(row=6, column=0, columnspan=2, padx=12, pady=(0, 6), sticky="ew")

        # 縦方向スペーサー
        self.form_frame.grid_rowconfigure(7, weight=1)

        # フォーム操作ボタン
        form_btn_frame = ctk.CTkFrame(self.form_frame, fg_color="transparent")
        form_btn_frame.grid(row=8, column=0, columnspan=2, padx=10, pady=(4, 10), sticky="ew")
        form_btn_frame.grid_columnconfigure(0, weight=1)
        form_btn_frame.grid_columnconfigure(1, weight=1)

        # 1段目: 新規項目を入力 (左) & 選択した用語を削除 (右)
        self.btn_clear_form = ctk.CTkButton(
            form_btn_frame,
            text="新規項目を入力",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11),
            fg_color=ui_theme.BG_DISABLED,
            hover_color=ui_theme.BG_HOVER_LIGHT,
            text_color=ui_theme.TEXT_LABEL_DIM,
            border_color=ui_theme.BORDER_MUTED,
            border_width=1,
            height=32,
            corner_radius=4,
            command=self.clear_form,
        )
        self.btn_clear_form.grid(row=0, column=0, padx=(0, 4), pady=(0, 6), sticky="ew")

        self.btn_delete_term = ctk.CTkButton(
            form_btn_frame,
            text="選択した用語を削除",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=11, weight="bold"),
            fg_color=ui_theme.TINT_RED_BG,
            hover_color=ui_theme.TINT_RED_HOVER,
            text_color=ui_theme.TINT_RED_TEXT,
            border_color=ui_theme.TINT_RED_BORDER,
            border_width=1,
            height=32,
            corner_radius=4,
            command=self.delete_selected_term,
            state="disabled",
        )
        self.btn_delete_term.grid(row=0, column=1, padx=(4, 0), pady=(0, 6), sticky="ew")

        # 2段目: リストに追加／更新 (全幅)
        self.btn_add_or_update = ctk.CTkButton(
            form_btn_frame,
            text="リストに追加／更新",
            font=ctk.CTkFont(family=DEFAULT_JP_FONT, size=12, weight="bold"),
            fg_color=ui_theme.TINT_BLUE_BG,
            hover_color=ui_theme.TINT_BLUE_HOVER,
            text_color=ui_theme.TINT_BLUE_TEXT,
            border_color=ui_theme.ACCENT_PRIMARY,
            border_width=1,
            height=34,
            corner_radius=4,
            command=self.add_or_update_term,
        )
        self.btn_add_or_update.grid(row=1, column=0, columnspan=2, padx=0, pady=0, sticky="ew")

    # ------------------------------------------------------------------
    # 有効／無効トグル処理
    # ------------------------------------------------------------------
    def _on_dict_enabled_toggled(self):
        is_enabled = bool(self.var_dict_enabled.get())
        self._apply_enabled_state(is_enabled)

    def _apply_enabled_state(self, is_enabled: bool):
        # 1. 指示プロンプト
        if is_enabled:
            self.text_instruction.configure(
                state="normal",
                fg_color=ui_theme.BG_INPUT,
                text_color=ui_theme.TEXT_PRIMARY,
                border_color=ui_theme.BORDER_MID_GRAY,
            )
            self.lbl_inst_title.configure(text_color=ui_theme.TEXT_BODY)
        else:
            self.text_instruction.configure(
                state="disabled",
                fg_color=ui_theme.BG_DISABLED,
                text_color=ui_theme.TEXT_DISABLED,
                border_color=ui_theme.BORDER_MUTED,
            )
            self.lbl_inst_title.configure(text_color=ui_theme.TEXT_DISABLED)

        # 2. 一覧テーブル (Treeview)
        if is_enabled:
            self.tree_terms.configure(style="DictTree.Treeview")
            self.table_frame.configure(border_color=ui_theme.BORDER_STRONG)
            self.lbl_terms_title.configure(text_color=ui_theme.TEXT_PRIMARY)
            self.lbl_terms_count.configure(text_color=ui_theme.TEXT_HINT)
        else:
            self.tree_terms.configure(style="DictTreeDisabled.Treeview")
            self.table_frame.configure(border_color=ui_theme.BORDER_MUTED)
            self.lbl_terms_title.configure(text_color=ui_theme.TEXT_DISABLED)
            self.lbl_terms_count.configure(text_color=ui_theme.TEXT_DISABLED)
            sel = self.tree_terms.selection()
            if sel:
                self.tree_terms.selection_remove(sel)

        # 3. フォーム入力欄
        if is_enabled:
            self.entry_canonical.configure(state="normal", fg_color=ui_theme.BG_INPUT, text_color=ui_theme.TEXT_PRIMARY)
            self.entry_readings.configure(state="normal", fg_color=ui_theme.BG_INPUT, text_color=ui_theme.TEXT_PRIMARY)
            self.combo_category.configure(state="normal", fg_color=ui_theme.BG_INPUT, text_color=ui_theme.TEXT_PRIMARY)
            self.form_frame.configure(fg_color=ui_theme.BG_SURFACE_SUBTLE, border_color=ui_theme.BORDER_STRONG)
            self.lbl_form_title.configure(text_color=ui_theme.TEXT_LABEL_DIM)
            self.lbl_field_canonical.configure(text_color=ui_theme.TEXT_PRIMARY)
            self.lbl_field_readings.configure(text_color=ui_theme.TEXT_PRIMARY)
            self.lbl_field_category.configure(text_color=ui_theme.TEXT_PRIMARY)
        else:
            self.entry_canonical.configure(state="disabled", fg_color=ui_theme.BG_DISABLED, text_color=ui_theme.TEXT_DISABLED)
            self.entry_readings.configure(state="disabled", fg_color=ui_theme.BG_DISABLED, text_color=ui_theme.TEXT_DISABLED)
            self.combo_category.configure(state="disabled", fg_color=ui_theme.BG_DISABLED, text_color=ui_theme.TEXT_DISABLED)
            self.form_frame.configure(fg_color=ui_theme.BG_DISABLED, border_color=ui_theme.BORDER_MUTED)
            self.lbl_form_title.configure(text_color=ui_theme.TEXT_DISABLED)
            self.lbl_field_canonical.configure(text_color=ui_theme.TEXT_DISABLED)
            self.lbl_field_readings.configure(text_color=ui_theme.TEXT_DISABLED)
            self.lbl_field_category.configure(text_color=ui_theme.TEXT_DISABLED)

        # 4. フォームボタン
        if is_enabled:
            self.btn_clear_form.configure(
                state="normal",
                fg_color=ui_theme.BG_DISABLED,
                hover_color=ui_theme.BG_HOVER_LIGHT,
                text_color=ui_theme.TEXT_LABEL_DIM,
                border_color=ui_theme.BORDER_MUTED,
            )
            self.btn_add_or_update.configure(
                state="normal",
                fg_color=ui_theme.TINT_BLUE_BG,
                hover_color=ui_theme.TINT_BLUE_HOVER,
                text_color=ui_theme.TINT_BLUE_TEXT,
                border_color=ui_theme.ACCENT_PRIMARY,
            )
            self.btn_delete_term.configure(
                state="normal" if self.selected_term_index >= 0 else "disabled",
                fg_color=ui_theme.TINT_RED_BG if self.selected_term_index >= 0 else ui_theme.BG_DISABLED_SUBTLE,
                text_color=ui_theme.TINT_RED_TEXT if self.selected_term_index >= 0 else ui_theme.TEXT_DISABLED,
                border_color=ui_theme.TINT_RED_BORDER if self.selected_term_index >= 0 else ui_theme.BORDER_MUTED,
            )
        else:
            self.btn_clear_form.configure(
                state="disabled",
                fg_color=ui_theme.BG_DISABLED_SUBTLE,
                text_color=ui_theme.TEXT_DISABLED,
                border_color=ui_theme.BORDER_MUTED,
            )
            self.btn_add_or_update.configure(
                state="disabled",
                fg_color=ui_theme.BG_DISABLED_SUBTLE,
                text_color=ui_theme.TEXT_DISABLED,
                border_color=ui_theme.BORDER_MUTED,
            )
            self.btn_delete_term.configure(
                state="disabled",
                fg_color=ui_theme.BG_DISABLED_SUBTLE,
                text_color=ui_theme.TEXT_DISABLED,
                border_color=ui_theme.BORDER_MUTED,
            )

    # ------------------------------------------------------------------
    # テーブル操作 & 選択
    # ------------------------------------------------------------------
    def _refresh_terms_table(self):
        """Treeview を現在の self.terms で更新"""
        for item in self.tree_terms.get_children():
            self.tree_terms.delete(item)

        valid_count = 0
        for idx, t in enumerate(self.terms):
            if not isinstance(t, dict):
                continue
            canon = str(t.get("canonical", "")).strip()
            raw_readings = t.get("readings", [])
            if isinstance(raw_readings, list):
                readings = ", ".join(str(r).strip() for r in raw_readings if str(r).strip())
            else:
                readings = str(raw_readings).strip()
            cat = str(t.get("category", "")).strip()

            self.tree_terms.insert("", "end", iid=str(idx), values=(canon, readings, cat))
            valid_count += 1

        self.lbl_terms_count.configure(text=f"登録件数: {valid_count} 件")

    def _on_tree_click(self, event):
        """一覧テーブルのクリック処理（再クリックでの選択解除・空白部分クリックでの新規入力モード復帰）"""
        if not bool(self.var_dict_enabled.get()):
            return "break"
        clicked_item = self.tree_terms.identify_row(event.y)
        current_selection = self.tree_terms.selection()

        # 空白エリアをクリック、または既に選択されている行を再度クリックした場合は選択解除
        if not clicked_item or (current_selection and clicked_item == current_selection[0]):
            self.clear_form()
            return "break"

    def _on_tree_select(self, event):
        if not bool(self.var_dict_enabled.get()):
            return
        selected = self.tree_terms.selection()
        if not selected:
            return
        try:
            idx = int(selected[0])
        except (ValueError, TypeError):
            return
        if 0 <= idx < len(self.terms):
            t = self.terms[idx]
            if not isinstance(t, dict):
                return
            self.selected_term_index = idx
            self.entry_canonical.delete(0, "end")
            self.entry_canonical.insert(0, str(t.get("canonical", "")).strip())

            raw_readings = t.get("readings", [])
            reading_str = ", ".join(str(r) for r in raw_readings) if isinstance(raw_readings, list) else str(raw_readings)
            self.entry_readings.delete(0, "end")
            self.entry_readings.insert(0, reading_str.strip())

            category = str(t.get("category", "")).strip() or "その他"
            self.combo_category.set(category)

            self.btn_add_or_update.configure(text="リストの選択行を更新")
            if bool(self.var_dict_enabled.get()):
                self.btn_delete_term.configure(
                    state="normal",
                    fg_color=ui_theme.TINT_RED_BG,
                    text_color=ui_theme.TINT_RED_TEXT,
                    border_color=ui_theme.TINT_RED_BORDER,
                )

    def clear_form(self):
        """入力欄を初期化し新規追加モードへ戻す"""
        self.selected_term_index = -1
        selected = self.tree_terms.selection()
        if selected:
            self.tree_terms.selection_remove(selected)
        self.entry_canonical.delete(0, "end")
        self.entry_readings.delete(0, "end")
        self.combo_category.set("薬品名")
        self.btn_add_or_update.configure(text="リストに追加／更新")
        self.btn_delete_term.configure(
            state="disabled",
            fg_color=ui_theme.BG_DISABLED_SUBTLE,
            text_color=ui_theme.TEXT_DISABLED,
            border_color=ui_theme.BORDER_MUTED,
        )
        self.btn_clear_form.configure(text="新規項目を入力")

    # ------------------------------------------------------------------
    # 用語の追加・更新・削除
    # ------------------------------------------------------------------
    def add_or_update_term(self):
        # 改行・キャリッジリターンを除去してサニタイズ
        canon = (
            self.entry_canonical.get()
            .replace("\r", " ")
            .replace("\n", " ")
            .strip()
        )
        if not canon:
            messagebox.showwarning("入力エラー", "語句（正式名称）を入力してください。", parent=self)
            return

        raw_readings = self.entry_readings.get().replace("\r", " ").replace("\n", " ")
        # カンマまたは読点で分割
        readings = [
            r.strip()
            for r in raw_readings.replace("、", ",").split(",")
            if r.strip()
        ]

        category = self.combo_category.get().replace("\r", " ").replace("\n", " ").strip()
        if not category:
            category = "その他"

        term_entry = {
            "canonical": canon,
            "readings": readings,
            "category": category,
        }

        # 新規登録時の重複チェック
        if self.selected_term_index < 0:
            existing_idx = None
            for idx, t in enumerate(self.terms):
                if not isinstance(t, dict):
                    continue
                if str(t.get("canonical", "")).strip().lower() == canon.lower():
                    existing_idx = idx
                    break
            if existing_idx is not None:
                if messagebox.askyesno(
                    "重複確認",
                    f"用語「{canon}」は既に登録されています。\n既存の登録内容を上書き更新しますか？",
                    parent=self,
                ):
                    self.terms[existing_idx] = term_entry
                else:
                    return
            else:
                self.terms.append(term_entry)
        else:
            # 既存項目の更新
            # 1. インデックスの境界チェック
            if not (isinstance(self.selected_term_index, int) and 0 <= self.selected_term_index < len(self.terms)):
                messagebox.showerror("選択エラー", "選択中の用語が無効です。一覧から再選択してください。", parent=self)
                return

            # 2. 他項目との重複チェック（自身を除外）
            conflict_idx = None
            for idx, t in enumerate(self.terms):
                if idx == self.selected_term_index or not isinstance(t, dict):
                    continue
                if str(t.get("canonical", "")).strip().lower() == canon.lower():
                    conflict_idx = idx
                    break

            # 3. 重複が見つかった場合は編集拒否
            if conflict_idx is not None:
                conflict_canon = str(self.terms[conflict_idx].get("canonical", "")).strip()
                messagebox.showwarning(
                    "用語の重複エラー",
                    f"用語「{conflict_canon}」は既に別の項目として登録されています。\n"
                    "他の用語と同じ語句に変更することはできません。\n"
                    "名称を変更するか、既存項目の編集を行ってください。",
                    parent=self,
                )
                return

            # 4. 重複がない場合は選択行を更新
            self.terms[self.selected_term_index] = term_entry

        self._refresh_terms_table()
        self.clear_form()

    def delete_selected_term(self):
        selected = self.tree_terms.selection()
        if not selected:
            messagebox.showwarning("選択エラー", "削除する用語を一覧から選択してください。", parent=self)
            return
        try:
            idx = int(selected[0])
        except (ValueError, TypeError):
            return
        if 0 <= idx < len(self.terms):
            entry = self.terms[idx]
            canon = str(entry.get("canonical", "")).strip() if isinstance(entry, dict) else ""
            if messagebox.askyesno("削除確認", f"用語「{canon}」を辞書から削除しますか？", parent=self):
                self.terms.pop(idx)
                self._refresh_terms_table()
                self.clear_form()

    # ------------------------------------------------------------------
    # 変更検知と保存
    # ------------------------------------------------------------------
    def is_modified(self) -> bool:
        cur_enabled = bool(self.var_dict_enabled.get())
        cur_inst = self.text_instruction.get("1.0", "end-1c")
        current_json = self._serialize_state(cur_enabled, cur_inst, self.terms)
        return current_json != self.initial_json

    def _commit_settings_to_storage(self) -> bool:
        cur_enabled = bool(self.var_dict_enabled.get())
        cur_inst = self.text_instruction.get("1.0", "end-1c").strip()
        if not cur_inst:
            cur_inst = ConfigManager.DEFAULT_DICT_INSTRUCTION

        clean_terms = []
        for t in self.terms:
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
            else:
                readings = [str(raw_readings).replace("\r", " ").replace("\n", " ").strip()]
            category = str(t.get("category", "その他")).replace("\r", " ").replace("\n", " ").strip()
            clean_terms.append({
                "canonical": canon,
                "readings": readings,
                "category": category,
            })

        dict_data = {
            "enabled": cur_enabled,
            "instruction": cur_inst,
            "terms": clean_terms,
        }

        try:
            self.config_manager.save_dictionary(dict_data)
            self.initial_json = self._serialize_state(cur_enabled, cur_inst, clean_terms)
            self.dict_enabled = cur_enabled
            self.dict_instruction = cur_inst
            self.terms = clean_terms

            if self.on_settings_saved:
                self.on_settings_saved(dict_data)
            return True
        except Exception as e:
            # 用語内容はログに出力しない
            self.logger.error("Failed to save dictionary: save error")
            safe_err = PrivacySanitizingFilter.sanitize_text(str(e))
            messagebox.showerror("保存エラー", f"辞書設定の保存中にエラーが発生しました:\n{safe_err}", parent=self)
            return False

    def _close(self):
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    def save_settings_in_place(self):
        if self._commit_settings_to_storage():
            messagebox.showinfo("保存完了", "補助辞書の設定を保存しました。そのまま編集を継続できます。", parent=self)

    def save_and_close(self):
        if self._commit_settings_to_storage():
            self._close()

    def cancel_and_close(self):
        self.on_close_requested()

    def on_close_requested(self):
        if self.is_modified():
            if not messagebox.askyesno(
                "変更の破棄確認",
                "編集中の用語辞書の内容が保存されていません。\n変更を破棄して画面を閉じますか？",
                parent=self,
            ):
                return
        self._close()
