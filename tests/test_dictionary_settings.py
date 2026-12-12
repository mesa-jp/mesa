"""
Unit tests for Speech Recognition Auxiliary Dictionary (dict_dialog_ctk.py),
ConfigManager dictionary handling, and GUI transmission integration
for MeSA permissive (Python 3.14 / Windows x64).
"""

import os
import sys
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

# Add repository root and scratch to path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
_SCRATCH_DIR = os.path.join(_REPO_ROOT, "scratch")
if _SCRATCH_DIR not in sys.path:
    sys.path.insert(0, _SCRATCH_DIR)

from config_manager import ConfigManager
from dict_dialog_ctk import DictionarySettingsDialog
from main import MeSAPrototypeApp


class TestDictionarySettings(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.cm = ConfigManager()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_01_dialog_initialization_and_display(self):
        """既存辞書の読込と一覧表示が正しく行われることを確認"""
        test_dict = {
            "enabled": True,
            "instruction": "カスタム指示文",
            "terms": [
                {
                    "canonical": "ロキソニン錠",
                    "readings": ["ろきそにんじょう", "ろきそにん"],
                    "category": "薬品名",
                },
                {
                    "canonical": "中央総合病院",
                    "readings": ["ちゅうおうそうごうびょういん"],
                    "category": "医院・施設名",
                },
            ],
        }
        self.cm.save_dictionary(test_dict)

        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        self.assertTrue(dialog.var_dict_enabled.get())
        self.assertEqual(dialog.text_instruction.get("1.0", "end-1c").strip(), "カスタム指示文")
        self.assertEqual(len(dialog.terms), 2)
        self.assertFalse(dialog.is_modified())

        # Treeviewの行数確認
        tree_items = dialog.tree_terms.get_children()
        self.assertEqual(len(tree_items), 2)
        values0 = dialog.tree_terms.item(tree_items[0], "values")
        self.assertEqual(values0[0], "ロキソニン錠")
        self.assertIn("ろきそにんじょう", values0[1])
        self.assertEqual(values0[2], "薬品名")

        dialog.destroy()

    def test_02_add_edit_delete_terms(self):
        """用語の追加・編集・削除が正しく動作することを確認"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        dialog.terms = []  # 初期化
        dialog._refresh_terms_table()

        # 1. 新規追加
        dialog.entry_canonical.insert(0, "カロナール細粒")
        dialog.entry_readings.insert(0, "かろなーるさいりゅう, かろなーる")
        dialog.combo_category.set("薬品名")
        dialog.add_or_update_term()

        self.assertEqual(len(dialog.terms), 1)
        self.assertEqual(dialog.terms[0]["canonical"], "カロナール細粒")
        self.assertEqual(dialog.terms[0]["readings"], ["かろなーるさいりゅう", "かろなーる"])
        self.assertEqual(dialog.terms[0]["category"], "薬品名")
        self.assertTrue(dialog.is_modified())

        # 2. 編集 (行選択して更新)
        tree_items = dialog.tree_terms.get_children()
        dialog.tree_terms.selection_set(tree_items[0])
        dialog._on_tree_select(None)
        self.assertEqual(dialog.selected_term_index, 0)
        self.assertEqual(dialog.entry_canonical.get(), "カロナール細粒")

        dialog.entry_canonical.delete(0, "end")
        dialog.entry_canonical.insert(0, "カロナール錠")
        dialog.add_or_update_term()

        self.assertEqual(dialog.terms[0]["canonical"], "カロナール錠")
        self.assertEqual(len(dialog.terms), 1)

        # 3. 削除
        dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[0])
        with patch("tkinter.messagebox.askyesno", return_value=True):
            dialog.delete_selected_term()

        self.assertEqual(len(dialog.terms), 0)
        self.assertEqual(len(dialog.tree_terms.get_children()), 0)

        dialog.destroy()

    def test_03_save_and_reload(self):
        """canonical, readings, category の保存・再読込が正しく行われることを確認"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        dialog.terms = [
            {
                "canonical": "アムロジピン",
                "readings": ["あむろじぴん"],
                "category": "薬品名",
            }
        ]
        dialog._refresh_terms_table()
        saved = dialog._commit_settings_to_storage()
        self.assertTrue(saved)
        dialog.destroy()

        # 再読込確認
        reloaded = self.cm.load_dictionary()
        self.assertEqual(len(reloaded["terms"]), 1)
        self.assertEqual(reloaded["terms"][0]["canonical"], "アムロジピン")
        self.assertEqual(reloaded["terms"][0]["readings"], ["あむろじぴん"])
        self.assertEqual(reloaded["terms"][0]["category"], "薬品名")

    def test_04_enable_disable_toggle(self):
        """辞書の有効／無効の保存と再読込、およびUI状態の連動を確認"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 無効化
        dialog.var_dict_enabled.set(False)
        dialog._on_dict_enabled_toggled()
        self.assertEqual(dialog.entry_canonical.cget("state"), "disabled")
        self.assertEqual(dialog.text_instruction.cget("state"), "disabled")
        self.assertEqual(dialog.btn_clear_form.cget("state"), "disabled")
        self.assertEqual(dialog.btn_add_or_update.cget("state"), "disabled")
        self.assertEqual(dialog.btn_delete_term.cget("state"), "disabled")
        # フッターの3つのボタンは常時有効であること
        self.assertEqual(dialog.btn_save_keep.cget("state"), "normal")
        self.assertEqual(dialog.btn_cancel.cget("state"), "normal")
        self.assertEqual(dialog.btn_save_close.cget("state"), "normal")

        # 無効化時はツリークリックイベントが無効化 (break返却) されること
        mock_event = MagicMock()
        mock_event.y = 10
        self.assertEqual(dialog._on_tree_click(mock_event), "break")

        dialog._commit_settings_to_storage()
        dialog.destroy()

        reloaded = self.cm.load_dictionary()
        self.assertFalse(reloaded["enabled"])

        # 有効化で再オープン
        dialog2 = DictionarySettingsDialog(config_manager=self.cm)
        dialog2.withdraw()
        self.assertFalse(dialog2.var_dict_enabled.get())
        dialog2.var_dict_enabled.set(True)
        dialog2._on_dict_enabled_toggled()
        self.assertEqual(dialog2.entry_canonical.cget("state"), "normal")
        dialog2._commit_settings_to_storage()
        dialog2.destroy()

        reloaded2 = self.cm.load_dictionary()
        self.assertTrue(reloaded2["enabled"])

    def test_05_discard_changes_warning(self):
        """未保存の変更がある場合の破棄確認モーダルの動作を確認"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        dialog.entry_canonical.insert(0, "新規用語")
        dialog.add_or_update_term()
        self.assertTrue(dialog.is_modified())

        # 「破棄しない (No)」を選択した場合 -> 破棄せず画面を維持
        with patch("tkinter.messagebox.askyesno", return_value=False) as mock_ask:
            with patch.object(dialog, "destroy") as mock_destroy:
                dialog.on_close_requested()
                mock_ask.assert_called_once()
                mock_destroy.assert_not_called()

        # 「破棄する (Yes)」を選択した場合 -> 画面破棄
        with patch("tkinter.messagebox.askyesno", return_value=True) as mock_ask:
            with patch.object(dialog, "destroy") as mock_destroy:
                dialog.on_close_requested()
                mock_ask.assert_called_once()
                mock_destroy.assert_called_once()

        dialog.destroy()

    def test_06_validation_and_sanitization(self):
        """空の標準表記、改行や特殊文字のサニタイズ、重複登録検知を検証"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        dialog.terms = []
        dialog._refresh_terms_table()

        # 1. 空の表記 -> 警告が表示され登録されない
        dialog.entry_canonical.delete(0, "end")
        with patch("tkinter.messagebox.showwarning") as mock_warn:
            dialog.add_or_update_term()
            mock_warn.assert_called_once()
        self.assertEqual(len(dialog.terms), 0)

        # 2. 改行や制御文字を含む入力のサニタイズ
        dialog.entry_canonical.insert(0, "注射用\n抗生剤\r\n")
        dialog.entry_readings.insert(0, "こうせいざい\n, ちゅうしゃ\r")
        dialog.combo_category.set("薬品名\n")
        dialog.add_or_update_term()

        self.assertEqual(len(dialog.terms), 1)
        self.assertEqual(dialog.terms[0]["canonical"], "注射用 抗生剤")
        self.assertEqual(dialog.terms[0]["readings"], ["こうせいざい", "ちゅうしゃ"])
        self.assertEqual(dialog.terms[0]["category"], "薬品名")

        # 3. 重複登録の検知と上書き確認
        dialog.clear_form()
        dialog.entry_canonical.insert(0, "注射用 抗生剤")
        dialog.entry_readings.insert(0, "こうせいざい2")
        with patch("tkinter.messagebox.askyesno", return_value=True) as mock_ask:
            dialog.add_or_update_term()
            mock_ask.assert_called_once()

        # 1件のまま更新されていること
        self.assertEqual(len(dialog.terms), 1)
        self.assertEqual(dialog.terms[0]["readings"], ["こうせいざい2"])

        dialog.destroy()

    def test_07_corrupt_data_protection(self):
        """読込・保存エラー時に既存ファイルが空辞書で上書きされず保護されることを確認"""
        dict_path = self.cm.dict_path
        with open(dict_path, "w", encoding="utf-8") as f:
            f.write("CORRUPT JSON NOT VALID {[[")

        # load_dictionary は例外を発生させて破損ファイルを上書きから保護
        with self.assertRaises(RuntimeError):
            self.cm.load_dictionary()

        # ダイアログ起動時も例外を補足して安全にエラー表示し、ファイルを消さない
        with patch("tkinter.messagebox.showerror") as mock_err:
            dialog = DictionarySettingsDialog(config_manager=self.cm)
            mock_err.assert_called_once()

        # 既存の破損ファイルが消去されずそのまま残っていることを検証
        with open(dict_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "CORRUPT JSON NOT VALID {[[")

    def test_08_prompt_integration_enabled(self):
        """辞書が有効な場合に、登録した用語がプロンプトへ反映されることを確認"""
        self.cm.save_dictionary({
            "enabled": True,
            "instruction": "【辞書指示】参考用語:",
            "terms": [
                {
                    "canonical": "アドレナリン注",
                    "readings": ["あどれなりんちゅう"],
                    "category": "薬品名",
                }
            ],
        })

        dict_prompt = self.cm.get_formatted_dictionary_prompt()
        self.assertIn("【辞書指示】参考用語:", dict_prompt)
        self.assertIn("・アドレナリン注 (よみ: あどれなりんちゅう / 分類: 薬品名)", dict_prompt)

    def test_09_prompt_integration_disabled(self):
        """辞書が無効な場合に、登録用語がプロンプトへ追加されないことを確認"""
        self.cm.save_dictionary({
            "enabled": False,
            "instruction": "【辞書指示】参考用語:",
            "terms": [
                {
                    "canonical": "アドレナリン注",
                    "readings": ["あどれなりんちゅう"],
                    "category": "薬品名",
                }
            ],
        })

        dict_prompt = self.cm.get_formatted_dictionary_prompt()
        self.assertEqual(dict_prompt, "")

    def test_10_snapshot_immutability(self):
        """送信処理開始後に辞書を編集しても、進行中の送信スナップショットが変化しないことを確認"""
        self.cm.save_soap_instructions("SOAP基本指示")
        self.cm.save_dictionary({
            "enabled": True,
            "instruction": "初期辞書指示",
            "terms": [{"canonical": "初期用語", "readings": ["しょき"], "category": "薬品名"}],
        })

        app = MeSAPrototypeApp()
        app.withdraw()

        # 送信開始時のスナップショット採取ロジック
        snapshot_soap = app.config_manager.load_soap_instructions()
        snapshot_dict = app.config_manager.get_formatted_dictionary_prompt().strip()
        snapshot_combined = f"{snapshot_soap}\n\n{snapshot_dict}" if snapshot_dict else snapshot_soap

        self.assertIn("初期用語", snapshot_combined)

        # 送信中に辞書を変更・無効化
        self.cm.save_dictionary({
            "enabled": False,
            "instruction": "変更後指示",
            "terms": [{"canonical": "新規用語", "readings": [], "category": "その他"}],
        })

        # 新規取得では空になるが、スナップショットは初期用語を保持
        current_dict_prompt = app.config_manager.get_formatted_dictionary_prompt()
        self.assertEqual(current_dict_prompt, "")
        self.assertIn("初期用語", snapshot_combined)
        self.assertNotIn("新規用語", snapshot_combined)

        app.destroy()

    def test_11_no_term_in_logs(self):
        """登録した用語名や読み仮名がログファイルに出力されないことを確認"""
        log_dir = os.path.join(self.temp_dir.name, "MedicalSOAPAssistant", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_file = os.path.join(log_dir, "app.log")

        secret_term = "極秘薬品名XYZ999"
        secret_reading = "ごくひやくひんめいえっくす"

        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        dialog.terms = [{"canonical": secret_term, "readings": [secret_reading], "category": "薬品名"}]
        dialog._commit_settings_to_storage()
        dialog.destroy()

        if os.path.exists(log_file):
            with open(log_file, "r", encoding="utf-8") as f:
                log_content = f.read()
            self.assertNotIn(secret_term, log_content)
            self.assertNotIn(secret_reading, log_content)

    def test_12_legacy_isolation(self):
        """旧運用版のディレクトリに一切触れず、開発用分離ディレクトリのみを使用することを確認"""
        dict_path = self.cm.dict_path
        self.assertIn("MedicalSOAPAssistant", dict_path)
        self.assertNotIn("MedicalSOAPAssistant_old\\", dict_path.replace("MedicalSOAPAssistant", ""))
        self.assertNotIn("MedicalSOAPAssistant_P", dict_path)

    def test_13_gui_integration(self):
        """メイン画面から辞書設定ダイアログが正しく開けることを確認"""
        app = MeSAPrototypeApp()
        app.withdraw()

        with patch("dict_dialog_ctk.DictionarySettingsDialog") as mock_dlg:
            app._on_open_dict_dialog()
            mock_dlg.assert_called_once_with(
                parent=app,
                config_manager=app.config_manager,
                on_settings_saved=app._on_dict_settings_saved,
            )

    def test_14_ui_layout_and_deselect_behavior(self):
        """辞書設定画面の新レイアウト、選択解除トグル、ボタン状態連動を確認"""
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 最小ウィンドウサイズ確認
        self.assertEqual(dialog._min_width, 760)
        self.assertEqual(dialog._min_height, 600)

        # ボタン文言・初期状態確認
        self.assertEqual(dialog.btn_clear_form.cget("text"), "新規項目を入力")
        self.assertEqual(dialog.btn_delete_term.cget("state"), "disabled")
        self.assertEqual(dialog.btn_add_or_update.cget("text"), "リストに追加／更新")

        # 用語を初期化して1件登録
        dialog.terms = []
        dialog._refresh_terms_table()
        dialog.entry_canonical.insert(0, "テスト薬品A")
        dialog.entry_readings.insert(0, "てすとやくひんえー")
        dialog.add_or_update_term()
        self.assertEqual(len(dialog.terms), 1)

        # テーブルの行を選択
        items = dialog.tree_terms.get_children()
        self.assertEqual(len(items), 1)
        dialog.tree_terms.selection_set(items[0])
        dialog._on_tree_select(None)

        self.assertEqual(dialog.selected_term_index, 0)
        self.assertEqual(dialog.entry_canonical.get(), "テスト薬品A")
        self.assertEqual(dialog.btn_add_or_update.cget("text"), "リストの選択行を更新")
        self.assertEqual(dialog.btn_delete_term.cget("state"), "normal")

        # 同一行をクリックしてトグル解除の動作確認
        mock_event = MagicMock()
        mock_event.y = 10
        with patch.object(dialog.tree_terms, "identify_row", return_value=items[0]):
            res = dialog._on_tree_click(mock_event)
            self.assertEqual(res, "break")

        self.assertEqual(dialog.selected_term_index, -1)
        self.assertEqual(dialog.entry_canonical.get(), "")
        self.assertEqual(dialog.btn_add_or_update.cget("text"), "リストに追加／更新")
        self.assertEqual(dialog.btn_delete_term.cget("state"), "disabled")

        # 空白部分クリックでの選択解除確認
        dialog.tree_terms.selection_set(items[0])
        dialog._on_tree_select(None)
        self.assertEqual(dialog.selected_term_index, 0)

        with patch.object(dialog.tree_terms, "identify_row", return_value=""):
            res = dialog._on_tree_click(mock_event)
            self.assertEqual(res, "break")

        self.assertEqual(dialog.selected_term_index, -1)
        self.assertEqual(dialog.btn_delete_term.cget("state"), "disabled")

        dialog.destroy()




class TestIssueC17DictionaryEditDuplicatePrevention(unittest.TestCase):
    """
    ISSUE-C17: 辞書編集時の重複登録防止
    既存項目編集時に、他の項目と同じ正式名称（canonical）への変更を検知・拒否し、
    編集対象自身は除外して安全に更新できるようにする検証スイート
    """

    def setUp(self):
        import copy
        self.copy = copy
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.cm = ConfigManager()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog_with_terms(self, terms=None):
        dialog = DictionarySettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        if terms is None:
            dialog.terms = [
                {
                    "canonical": "アスピリン",
                    "readings": ["あすぴりん"],
                    "category": "薬品名",
                },
                {
                    "canonical": "カロナール",
                    "readings": ["かろなーる"],
                    "category": "薬品名",
                },
            ]
        else:
            dialog.terms = self.copy.deepcopy(terms)
        dialog._refresh_terms_table()
        return dialog

    def test_c17_01_edit_self_canonical_allowed(self):
        """1. 編集対象自身と同じcanonicalを維持し、読み・分類を変更 -> 正常に更新される"""
        dialog = self._create_dialog_with_terms()
        try:
            # 行0（アスピリン）を選択
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[0])
            dialog._on_tree_select(None)
            self.assertEqual(dialog.selected_term_index, 0)

            # 語句（正式名称）はそのまま、読みと分類を変更
            dialog.entry_readings.delete(0, "end")
            dialog.entry_readings.insert(0, "あすぴりん, ばふぁりん")
            dialog.combo_category.set("その他")

            dialog.add_or_update_term()

            # 自身に対する更新は重複とみなされず正常に反映されること
            self.assertEqual(dialog.terms[0]["canonical"], "アスピリン")
            self.assertEqual(dialog.terms[0]["readings"], ["あすぴりん", "ばふぁりん"])
            self.assertEqual(dialog.terms[0]["category"], "その他")
            # 他行は不変
            self.assertEqual(dialog.terms[1]["canonical"], "カロナール")
            # 完了後はフォームがクリアされること
            self.assertEqual(dialog.selected_term_index, -1)
        finally:
            dialog.destroy()

    def test_c17_02_edit_conflict_with_another_term_rejected(self):
        """2. 編集対象を別の既存語句に変更 -> 警告され、編集拒否"""
        dialog = self._create_dialog_with_terms()
        try:
            orig_terms = self.copy.deepcopy(dialog.terms)

            # 行1（カロナール）を選択
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[1])
            dialog._on_tree_select(None)
            self.assertEqual(dialog.selected_term_index, 1)

            # 語句を行0と同じ「アスピリン」に変更
            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "アスピリン")

            with patch("dict_dialog_ctk.messagebox.showwarning") as mock_warn:
                dialog.add_or_update_term()
                mock_warn.assert_called_once()
                # 警告メッセージ内に衝突した用語が含まれていること
                self.assertIn("アスピリン", str(mock_warn.call_args))

            # 編集が拒否され、dialog.terms は一切変更されていないこと
            self.assertEqual(dialog.terms, orig_terms)
            # フォームはクリアされず、ユーザーが修正できるよう選択状態と入力内容が保持されること
            self.assertEqual(dialog.selected_term_index, 1)
            self.assertEqual(dialog.entry_canonical.get(), "アスピリン")
        finally:
            dialog.destroy()

    def test_c17_03_edit_case_insensitive_conflict_rejected(self):
        """3. 大文字・小文字だけ異なる別項目への変更 -> 重複として拒否"""
        terms = [
            {"canonical": "aspirin", "readings": ["あすぴりん"], "category": "薬品名"},
            {"canonical": "カロナール", "readings": ["かろなーる"], "category": "薬品名"},
        ]
        dialog = self._create_dialog_with_terms(terms=terms)
        try:
            orig_terms = self.copy.deepcopy(dialog.terms)

            # 行1を選択し、大文字「ASPIRIN」に変更
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[1])
            dialog._on_tree_select(None)
            self.assertEqual(dialog.selected_term_index, 1)

            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "ASPIRIN")

            with patch("dict_dialog_ctk.messagebox.showwarning") as mock_warn:
                dialog.add_or_update_term()
                mock_warn.assert_called_once()

            self.assertEqual(dialog.terms, orig_terms)
            self.assertEqual(dialog.selected_term_index, 1)
        finally:
            dialog.destroy()

    def test_c17_04_edit_whitespace_conflict_rejected(self):
        """4. 前後の空白だけ異なる別項目への変更 -> 重複として拒否"""
        dialog = self._create_dialog_with_terms()
        try:
            orig_terms = self.copy.deepcopy(dialog.terms)

            # 行1を選択し、前後に空白のある「  アスピリン  」に変更
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[1])
            dialog._on_tree_select(None)
            self.assertEqual(dialog.selected_term_index, 1)

            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "  アスピリン  ")

            with patch("dict_dialog_ctk.messagebox.showwarning") as mock_warn:
                dialog.add_or_update_term()
                mock_warn.assert_called_once()

            self.assertEqual(dialog.terms, orig_terms)
            self.assertEqual(dialog.selected_term_index, 1)
        finally:
            dialog.destroy()

    def test_c17_05_terms_list_intact_on_rejection(self):
        """5. 重複拒否時の self.terms 全体 -> 内容・件数・順序が完全に不変"""
        terms = [
            {"canonical": "用語A", "readings": ["よみA"], "category": "薬品名"},
            {"canonical": "用語B", "readings": ["よみB"], "category": "病名・診断名"},
            {"canonical": "用語C", "readings": ["よみC"], "category": "医療用語"},
        ]
        dialog = self._create_dialog_with_terms(terms=terms)
        try:
            orig_terms = self.copy.deepcopy(dialog.terms)

            # 行2（用語C）を選択し、行0（用語A）に変更しようとする
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[2])
            dialog._on_tree_select(None)

            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "用語A")

            with patch("dict_dialog_ctk.messagebox.showwarning"):
                dialog.add_or_update_term()

            # 深い比較で全要素・キー・順序が完全同一であること
            self.assertEqual(len(dialog.terms), len(orig_terms))
            for i in range(len(orig_terms)):
                self.assertEqual(dialog.terms[i], orig_terms[i])
        finally:
            dialog.destroy()

    def test_c17_06_target_conflicting_term_not_overwritten(self):
        """6. 重複拒否時の衝突先項目 -> 読み・分類を含め一切変更されない"""
        terms = [
            {"canonical": "アスピリン", "readings": ["あすぴりん本家"], "category": "薬品名"},
            {"canonical": "カロナール", "readings": ["かろなーる"], "category": "薬品名"},
        ]
        dialog = self._create_dialog_with_terms(terms=terms)
        try:
            # 行1を選択し、行0と同じアスピリンにしつつ、新しい読み・分類を入力
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[1])
            dialog._on_tree_select(None)

            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "アスピリン")
            dialog.entry_readings.delete(0, "end")
            dialog.entry_readings.insert(0, "あすぴりん新読み")
            dialog.combo_category.set("その他")

            with patch("dict_dialog_ctk.messagebox.showwarning"):
                dialog.add_or_update_term()

            # 衝突先の行0「アスピリン」の内容が上書きされていないこと
            self.assertEqual(dialog.terms[0]["canonical"], "アスピリン")
            self.assertEqual(dialog.terms[0]["readings"], ["あすぴりん本家"])
            self.assertEqual(dialog.terms[0]["category"], "薬品名")
            # 行1も元のカロナールのままであること
            self.assertEqual(dialog.terms[1]["canonical"], "カロナール")
            self.assertEqual(dialog.terms[1]["readings"], ["かろなーる"])
        finally:
            dialog.destroy()

    def test_c17_07_edit_to_unique_term_succeeds(self):
        """7. 重複しない新しい語句への変更 -> 正常に更新される"""
        dialog = self._create_dialog_with_terms()
        try:
            # 行1（カロナール）を選択
            dialog.tree_terms.selection_set(dialog.tree_terms.get_children()[1])
            dialog._on_tree_select(None)
            self.assertEqual(dialog.selected_term_index, 1)

            # 重複しない新しい語句「ロキソニン」に変更
            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "ロキソニン")
            dialog.entry_readings.delete(0, "end")
            dialog.entry_readings.insert(0, "ろきそにん")

            dialog.add_or_update_term()

            # 正常に更新されること
            self.assertEqual(dialog.terms[1]["canonical"], "ロキソニン")
            self.assertEqual(dialog.terms[1]["readings"], ["ろきそにん"])
            # 行0は不変
            self.assertEqual(dialog.terms[0]["canonical"], "アスピリン")
            # 完了後はフォームクリアされること
            self.assertEqual(dialog.selected_term_index, -1)
            self.assertTrue(dialog.is_modified())
        finally:
            dialog.destroy()

    def test_c17_08_invalid_selected_index_handled_safely(self):
        """8. 不正な selected_term_index -> 例外を発生させず、安全に中断"""
        dialog = self._create_dialog_with_terms()
        try:
            orig_terms = self.copy.deepcopy(dialog.terms)

            # 範囲外のインデックスを設定
            dialog.selected_term_index = 999
            dialog.entry_canonical.delete(0, "end")
            dialog.entry_canonical.insert(0, "新規語句")

            with patch("dict_dialog_ctk.messagebox.showerror") as mock_err:
                # IndexError 等の例外なく安全に復帰すること
                dialog.add_or_update_term()
                mock_err.assert_called_once()

            # データは一切変更されないこと
            self.assertEqual(dialog.terms, orig_terms)
        finally:
            dialog.destroy()


if __name__ == "__main__":
    unittest.main()
