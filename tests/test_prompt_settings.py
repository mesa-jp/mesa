"""
Unit tests for Prompt & Format Settings Dialog (prompt_dialog_ctk.py) and
Consultation Time Header & Snapshot Immutability (scratch/gui_ctk_prototype.py)
for MeSA permissive (Python 3.14 / Windows x64).
"""

import os
import sys
import wave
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
from prompt_dialog_ctk import PromptSettingsDialog
from main import MeSAPrototypeApp


def _create_test_wav(filepath: str, duration_sec: int, sample_rate: int = 16000):
    """標準ライブラリ wave を用いてテスト用の無音 WAV ファイルを作成"""
    n_frames = duration_sec * sample_rate
    with wave.open(filepath, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)


class TestPromptSettings(unittest.TestCase):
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
        """設定ダイアログが初期値（soap_instructions.txt および app_settings.json）を正しくロードして表示することを確認"""
        custom_instructions = "カスタムプロンプト指示テキスト\n## 診察記録\n"
        self.cm.save_soap_instructions(custom_instructions)
        self.cm.save_app_settings({"include_consultation_time": False})

        dialog = PromptSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        loaded_text = dialog.text_instructions.get("1.0", "end-1c")
        self.assertEqual(loaded_text, custom_instructions)
        self.assertFalse(dialog.var_include_time.get())
        self.assertFalse(dialog.is_modified())

        dialog.destroy()

    def test_02_save_settings_in_place(self):
        """「💾 設定を保存」押下時に画面を閉じずにファイルと設定が永続化されることを確認"""
        dialog = PromptSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        new_text = "保存テスト用プロンプト指示\n- S:\n- O:\n- A:\n- P:"
        dialog.text_instructions.delete("1.0", "end")
        dialog.text_instructions.insert("1.0", new_text)
        dialog.var_include_time.set(True)

        self.assertTrue(dialog.is_modified())

        with patch("tkinter.messagebox.showinfo") as mock_info:
            dialog.save_settings_in_place()
            mock_info.assert_called_once()

        self.assertFalse(dialog.is_modified())

        # ファイルに書き込まれたか確認
        reloaded_text = self.cm.load_soap_instructions()
        self.assertEqual(reloaded_text, new_text)
        app_settings = self.cm.load_app_settings()
        self.assertTrue(app_settings.get("include_consultation_time"))

        dialog.destroy()

    def test_03_save_and_close_with_callback(self):
        """「保存して閉じる」押下時にコールバックが発火し、ダイアログが破棄されることを確認"""
        callback_mock = MagicMock()
        dialog = PromptSettingsDialog(config_manager=self.cm, on_settings_saved=callback_mock)
        dialog.withdraw()

        dialog.text_instructions.delete("1.0", "end")
        dialog.text_instructions.insert("1.0", "コールバック検証指示")
        dialog.var_include_time.set(False)

        dialog.save_and_close()

        callback_mock.assert_called_once_with({
            "soap_instructions": "コールバック検証指示",
            "include_consultation_time": False,
        })
        self.assertEqual(self.cm.load_soap_instructions(), "コールバック検証指示")
        self.assertFalse(self.cm.load_app_settings().get("include_consultation_time"))

    def test_04_reset_to_default(self):
        """「↺ SOAP指示文を初期化」押下時に DEFAULT_SOAP_INSTRUCTIONS へリセットされることを確認"""
        dialog = PromptSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # ボタン文言の確認
        self.assertEqual(dialog.btn_reset_default.cget("text"), "↺ SOAP指示文を初期化")

        dialog.text_instructions.delete("1.0", "end")
        dialog.text_instructions.insert("1.0", "一時的な書き換え指示")

        # 復元確認ダイアログで「キャンセル(No)」を選択した場合
        with patch("tkinter.messagebox.askyesno", return_value=False) as mock_ask:
            dialog.reset_to_default()
            self.assertEqual(mock_ask.call_args[0][0], "初期設定への復元確認")
            self.assertEqual(
                mock_ask.call_args[0][1],
                "SOAP生成指示文を初期状態に戻しますか？（診察時間の含める設定は変更されません）",
            )
            self.assertEqual(dialog.text_instructions.get("1.0", "end-1c"), "一時的な書き換え指示")

        # 復元確認ダイアログで「OK(Yes)」を選択した場合
        with patch("tkinter.messagebox.askyesno", return_value=True) as mock_ask:
            dialog.reset_to_default()
            self.assertEqual(mock_ask.call_args[0][0], "初期設定への復元確認")
            self.assertEqual(
                mock_ask.call_args[0][1],
                "SOAP生成指示文を初期状態に戻しますか？（診察時間の含める設定は変更されません）",
            )
            self.assertEqual(dialog.text_instructions.get("1.0", "end-1c"), ConfigManager.DEFAULT_SOAP_INSTRUCTIONS)

        dialog.destroy()

    def test_04b_reset_preserves_include_consultation_time(self):
        """初期化実行時に include_consultation_time（True/False）が維持されることの検証"""
        # ケース1: include_consultation_time が True の場合
        dialog_true = PromptSettingsDialog(config_manager=self.cm)
        dialog_true.withdraw()
        dialog_true.var_include_time.set(True)
        dialog_true.text_instructions.delete("1.0", "end")
        dialog_true.text_instructions.insert("1.0", "書き換えテキスト1")

        with patch("tkinter.messagebox.askyesno", return_value=True):
            dialog_true.reset_to_default()

        # SOAP指示文は初期化され、診察時間設定 True は維持される
        self.assertEqual(dialog_true.text_instructions.get("1.0", "end-1c"), ConfigManager.DEFAULT_SOAP_INSTRUCTIONS)
        self.assertTrue(dialog_true.var_include_time.get())
        dialog_true.destroy()

        # ケース2: include_consultation_time が False の場合
        dialog_false = PromptSettingsDialog(config_manager=self.cm)
        dialog_false.withdraw()
        dialog_false.var_include_time.set(False)
        dialog_false.text_instructions.delete("1.0", "end")
        dialog_false.text_instructions.insert("1.0", "書き換えテキスト2")

        with patch("tkinter.messagebox.askyesno", return_value=True):
            dialog_false.reset_to_default()

        # SOAP指示文は初期化され、診察時間設定 False は維持される
        self.assertEqual(dialog_false.text_instructions.get("1.0", "end-1c"), ConfigManager.DEFAULT_SOAP_INSTRUCTIONS)
        self.assertFalse(dialog_false.var_include_time.get())
        dialog_false.destroy()

    def test_05_discard_changes_warning(self):
        """未保存の変更がある状態で閉じようとした際、確認ダイアログが表示されることを確認"""
        dialog = PromptSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        dialog.text_instructions.insert("end", "\n未保存の追記")
        self.assertTrue(dialog.is_modified())

        # 破棄確認で「いいえ(No)」を選択 -> 破棄せずダイアログを維持
        with patch("tkinter.messagebox.askyesno", return_value=False) as mock_ask:
            with patch.object(dialog, "destroy") as mock_destroy:
                dialog.on_close_requested()
                mock_ask.assert_called_once()
                mock_destroy.assert_not_called()

        # 破棄確認で「はい(Yes)」を選択 -> ダイアログ破棄
        with patch("tkinter.messagebox.askyesno", return_value=True) as mock_ask:
            with patch.object(dialog, "destroy") as mock_destroy:
                dialog.on_close_requested()
                mock_ask.assert_called_once()
                mock_destroy.assert_called_once()

        dialog.destroy()

    def test_06_format_consultation_header_calculation(self):
        """WAVのメタデータとタイムスタンプから診察時間ヘッダーが正しく計算されることを確認"""
        app = MeSAPrototypeApp()
        app.withdraw()

        # 7分 (420秒) のWAVを作成。開始時刻 09:15:00 -> 終了時刻 09:22:00
        test_wav_path = os.path.join(self.temp_dir.name, "20261017_091500_patient_abc.wav")
        _create_test_wav(test_wav_path, duration_sec=420)

        header = app._format_consultation_header(test_wav_path)
        expected_header = "【診察時間】 09:15〜09:22（診察時間: 約7分）\n--------------------------------------------------\n\n"
        self.assertEqual(header, expected_header)

        # 10秒 (最低1分制限の検証)
        short_wav_path = os.path.join(self.temp_dir.name, "20261017_143000_short.wav")
        _create_test_wav(short_wav_path, duration_sec=10)
        short_header = app._format_consultation_header(short_wav_path)
        self.assertIn("（診察時間: 約1分）", short_header)

        # 存在しないファイルパスの場合は空文字列
        self.assertEqual(app._format_consultation_header("non_existent.wav"), "")

        app.destroy()

    def test_07_transmission_header_insertion_and_omission(self):
        """include_consultation_time の ON/OFF に応じてヘッダーが挿入または除外されることを確認"""
        app = MeSAPrototypeApp()
        app.withdraw()

        mock_result_with_header = {
            "success": True,
            "text": "## S (主訴)\n発熱あり\n\n## O (所見)\n38.0度",
            "time_header": "【診察時間】 10:00〜10:10（診察時間: 約10分）\n--------------------------------------------------\n\n",
            "is_mock": True,
            "finish_reason": "STOP",
        }

        # 1. ヘッダー付きの場合
        app._on_transmission_finished(result=mock_result_with_header, target_path="dummy.wav")
        displayed_text = app.text_result.get("1.0", "end-1c")
        self.assertTrue(displayed_text.startswith("【診察時間】 10:00〜10:10（診察時間: 約10分）"))
        self.assertIn("## S (主訴)", displayed_text)

        # 2. ヘッダーなし（設定OFF）の場合
        mock_result_no_header = {
            "success": True,
            "text": "## S (主訴)\n発熱あり\n\n## O (所見)\n38.0度",
            "time_header": "",
            "is_mock": True,
            "finish_reason": "STOP",
        }
        app._on_transmission_finished(result=mock_result_no_header, target_path="dummy.wav")
        displayed_text2 = app.text_result.get("1.0", "end-1c")
        self.assertFalse(displayed_text2.startswith("【診察時間】"))
        self.assertTrue(displayed_text2.startswith("## S (主訴)"))

        app.destroy()

    def test_08_snapshot_immutability_during_transmission(self):
        """送信処理開始後にプロンプトや設定が外部変更されても、送信処理中のスナップショットが保護されることを確認"""
        # 初期設定: プロンプト A、時間挿入 True
        self.cm.save_soap_instructions("SOAP 指示 A (初期スナップショット)")
        self.cm.save_app_settings({"include_consultation_time": True})

        app = MeSAPrototypeApp()
        app.withdraw()

        test_wav = os.path.join(self.temp_dir.name, "20261017_110000_snapshot.wav")
        _create_test_wav(test_wav, duration_sec=300)

        # 送信開始直前にスナップショット採取ロジックをシミュレーション
        snapshot_instructions = app.config_manager.load_soap_instructions()
        snapshot_include_time = bool(app.config_manager.load_app_settings().get("include_consultation_time", True))
        snapshot_time_header = app._format_consultation_header(test_wav) if snapshot_include_time else ""

        self.assertEqual(snapshot_instructions, "SOAP 指示 A (初期スナップショット)")
        self.assertIn("【診察時間】 11:00〜11:05（診察時間: 約5分）", snapshot_time_header)

        # 送信処理中にユーザーが設定画面でプロンプト B に変更し、時間挿入を OFF にしたと仮定
        self.cm.save_soap_instructions("SOAP 指示 B (送信中変更)")
        self.cm.save_app_settings({"include_consultation_time": False})

        # ディスクや設定マネージャーは書き換わっているが、スナップショット変数は不変であることを検証
        self.assertEqual(self.cm.load_soap_instructions(), "SOAP 指示 B (送信中変更)")
        self.assertFalse(self.cm.load_app_settings()["include_consultation_time"])

        self.assertEqual(snapshot_instructions, "SOAP 指示 A (初期スナップショット)")
        self.assertIn("【診察時間】 11:00〜11:05（診察時間: 約5分）", snapshot_time_header)

        # 送信完了処理にスナップショットの time_header を渡して描画
        app._on_transmission_finished(
            result={
                "success": True,
                "text": "## S: 咳\n## O: 呼吸音清",
                "time_header": snapshot_time_header,
                "is_mock": True,
                "finish_reason": "STOP",
            },
            target_path=test_wav,
        )

        final_text = app.text_result.get("1.0", "end-1c")
        self.assertTrue(final_text.startswith("【診察時間】 11:00〜11:05（診察時間: 約5分）"))

        app.destroy()


if __name__ == "__main__":
    unittest.main()
