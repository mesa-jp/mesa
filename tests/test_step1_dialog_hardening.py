"""
Step 1 Dialog & Helper Hardening Regression Tests
対象:
  1. ctk_messagebox.py (frozen ガード / prev_grab 復元 / 画面境界クランプ / target_modules)
  2. ime_helper.py (LOGFONTW.lfFaceName 31文字上限トリミング)
  3. mic_dialog_ctk.py (save_and_close での全タイマー停止・録音キャンセル・グラブ解放 / 破棄後 callback / 音声不正拒否 / エラーサニタイズ＆切り詰め)
  4. dict_dialog_ctk.py (カスタム分類保持 / 初期化読込失敗時の withdraw->grab_release->showerror->destroy / 非dict要素・不正選択ID耐性 / エラーサニタイズ)
  5. prompt_dialog_ctk.py (初期化読込失敗の Fail-Closed / app_settings 破損時の部分保存防止 / 未変更時の app_settings スキップ / エラーサニタイズ)
"""

import os
import sys
import types
import wave
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import ctk_messagebox
import ime_helper
import mic_dialog_ctk
import dict_dialog_ctk
import prompt_dialog_ctk
from config_manager import ConfigManager, AppSettingsStatus


class TestCTKMessageBoxHardening(unittest.TestCase):
    def test_get_any_mock_detects_other_settings_and_terms_consent(self):
        mock_fn = MagicMock()
        fake_other = types.SimpleNamespace(messagebox=types.SimpleNamespace(showerror=mock_fn))
        fake_terms = types.SimpleNamespace(messagebox=types.SimpleNamespace(showwarning=mock_fn))
        with patch.dict(
            sys.modules,
            {
                "other_settings_dialog_ctk": fake_other,
                "terms_consent": fake_terms,
            },
        ):
            self.assertIs(ctk_messagebox._get_any_mock("showerror"), mock_fn)
            self.assertIs(ctk_messagebox._get_any_mock("showwarning"), mock_fn)

    def test_frozen_mode_enables_modal_grab_and_restores_prev_grab(self):
        prev_modal = MagicMock()
        prev_modal.winfo_exists.return_value = True
        parent = MagicMock()
        parent.winfo_rootx.return_value = 100
        parent.winfo_rooty.return_value = 100
        parent.winfo_width.return_value = 800
        parent.winfo_height.return_value = 600

        with ExitStack() as stack:
            stack.enter_context(patch.object(ctk_messagebox.ctk.CTkToplevel, "__init__", return_value=None))
            stack.enter_context(patch.object(ctk_messagebox.ctk, "CTkLabel", return_value=MagicMock()))
            stack.enter_context(patch.object(ctk_messagebox.ctk, "CTkFrame", return_value=MagicMock()))
            stack.enter_context(patch.object(ctk_messagebox.ctk, "CTkButton", return_value=MagicMock()))
            stack.enter_context(patch.object(ctk_messagebox.ctk, "CTkFont", return_value=MagicMock()))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "title"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "resizable"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "configure"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "transient"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "iconbitmap"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "protocol"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "update_idletasks"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "winfo_screenwidth", return_value=1024))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "winfo_screenheight", return_value=768))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "winfo_reqwidth", return_value=9999))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "winfo_reqheight", return_value=9999))
            mock_geom = stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "geometry"))
            stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "grab_current", return_value=prev_modal))
            mock_grab = stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "grab_set"))
            mock_rel = stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "grab_release"))
            mock_wait = stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "wait_window"))
            mock_destroy = stack.enter_context(patch.object(ctk_messagebox.CTKMessageBox, "destroy"))
            stack.enter_context(patch.dict(os.environ, {"MESA_TEST_MODE": "1"}, clear=False))
            stack.enter_context(patch.object(sys, "frozen", True, create=True))

            dlg = ctk_messagebox.CTKMessageBox(title="テスト", message="本文", parent=parent)
            mock_grab.assert_called_once()
            mock_wait.assert_called_once_with(dlg)
            # 画面サイズ内にクランプされていること (1024-40=984, 768-72=696)
            size_calls = [c.args[0] for c in mock_geom.call_args_list]
            self.assertIn("984x696", size_calls)
            parent.winfo_rootx.assert_called_once()
            parent.winfo_rooty.assert_called_once()

            dlg._close()
            mock_rel.assert_called_once()
            mock_destroy.assert_called_once()
            prev_modal.grab_set.assert_called_once()

    def test_close_does_not_grab_non_modal_parent_when_prev_grab_is_none(self):
        parent = MagicMock()
        dlg = ctk_messagebox.CTKMessageBox.__new__(ctk_messagebox.CTKMessageBox)
        dlg.parent = parent
        dlg._prev_grab = None
        with patch.object(ctk_messagebox.CTKMessageBox, "grab_release"), \
             patch.object(ctk_messagebox.CTKMessageBox, "destroy"):
            dlg._close()
        parent.grab_set.assert_not_called()


class TestImeHelperHardening(unittest.TestCase):
    def test_long_font_name_is_truncated_to_31_chars(self):
        if sys.platform != "win32":
            self.skipTest("Windows only")

        captured = {}

        def fake_set_font(himc, ptr_lf):
            captured["face_name"] = ptr_lf._obj.lfFaceName
            return 1

        bound_callbacks = {}
        fake_widget = MagicMock()
        fake_widget._textbox = fake_widget
        fake_widget.winfo_id.return_value = 12345
        fake_widget.cget.return_value = ""
        fake_widget.bind.side_effect = lambda seq, cb, add=None: bound_callbacks.setdefault(seq, cb)

        with patch.object(ime_helper.imm32, "ImmGetContext", return_value=999), \
             patch.object(ime_helper.imm32, "ImmSetCompositionFontW", side_effect=fake_set_font), \
             patch.object(ime_helper.imm32, "ImmReleaseContext", return_value=1):
            long_name = "A" * 50
            ime_helper.setup_ime_font(fake_widget, font_name=long_name, font_size_px=13)
            self.assertIn("<FocusIn>", bound_callbacks)
            bound_callbacks["<FocusIn>"](None)

        self.assertEqual(captured.get("face_name"), "A" * 31)


class TestMicDialogHardening(unittest.TestCase):
    def _make_stub_dialog(self):
        dlg = mic_dialog_ctk.MicrophoneSettingsDialog.__new__(mic_dialog_ctk.MicrophoneSettingsDialog)
        dlg.logger = MagicMock()
        dlg.config_manager = MagicMock()
        dlg.test_recorder = MagicMock()
        dlg.on_settings_changed = None
        dlg.temp_dir = tempfile.gettempdir()
        dlg.test_audio_path = None
        dlg.test_history = []
        dlg.device_items = []
        dlg.saved_mic = None
        dlg.saved_api = None
        dlg.initial_saved_mic = None
        dlg.initial_saved_api = None
        dlg.is_test_recording = True
        dlg.is_playing = True
        dlg.test_countdown = 3
        dlg.device_poll_after_id = "id_poll"
        dlg.countdown_after_id = "id_cd"
        dlg.vu_after_id = "id_vu"
        dlg.playback_after_id = "id_play"
        dlg._is_closing = False
        dlg.combo_mic = MagicMock()
        dlg.combo_mic_var = MagicMock()
        dlg.btn_start_test = MagicMock()
        dlg.btn_play_test = MagicMock()
        dlg.btn_stop_test = MagicMock()
        dlg.test_volume_bar = MagicMock()
        dlg._apply_menu_item_colors = MagicMock()
        dlg._update_mic_status_label = MagicMock()
        dlg._cleanup_temp_files = MagicMock()
        dlg._save_mic_settings_to_storage = MagicMock(return_value=True)
        return dlg

    def test_save_and_close_cancels_all_timers_and_recording_and_releases_grab(self):
        dlg = self._make_stub_dialog()
        with patch.object(dlg, "after_cancel") as mock_cancel, \
             patch.object(dlg, "grab_release") as mock_rel, \
             patch.object(dlg, "destroy") as mock_destroy, \
             patch.object(mic_dialog_ctk.sd, "stop") as mock_sd_stop:
            dlg.save_and_close()

        cancelled = {c.args[0] for c in mock_cancel.call_args_list}
        self.assertEqual(cancelled, {"id_poll", "id_cd", "id_vu", "id_play"})
        dlg.test_recorder.cancel_recording.assert_called_once()
        mock_sd_stop.assert_called_once()
        mock_rel.assert_called_once()
        dlg._cleanup_temp_files.assert_called_once()
        mock_destroy.assert_called_once()
        self.assertTrue(dlg._is_closing)

    def test_after_callbacks_noop_when_destroyed(self):
        dlg = self._make_stub_dialog()
        with patch.object(dlg, "winfo_exists", return_value=False), \
             patch.object(mic_dialog_ctk.sd, "_terminate") as mock_term:
            dlg._on_device_poll_tick()
            dlg._on_countdown_tick()
            dlg._on_vu_tick()
            dlg._on_playback_finished()
        mock_term.assert_not_called()
        dlg.btn_start_test.configure.assert_not_called()
        dlg.test_volume_bar.set.assert_not_called()
        dlg.btn_play_test.configure.assert_not_called()

    def test_play_test_audio_rejects_empty_wav(self):
        dlg = self._make_stub_dialog()
        dlg.is_playing = False
        dlg.is_test_recording = False
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            wav_path = tf.name
        try:
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"")
            dlg.test_audio_path = wav_path
            with patch.object(dlg, "winfo_exists", return_value=True), \
                 patch.object(mic_dialog_ctk.messagebox, "showerror") as mock_err:
                dlg.play_test_audio()
            mock_err.assert_called_once()
            self.assertEqual(mock_err.call_args.kwargs.get("parent"), dlg)
        finally:
            try:
                os.remove(wav_path)
            except OSError:
                pass

    def test_record_test_result_sanitizes_and_truncates_error_detail(self):
        dlg = self._make_stub_dialog()
        dlg.config_manager.load_app_settings.return_value = {}
        raw = r"C:\Users\DrSecret\AppData\fail " + ("x" * 300)
        dlg._record_test_result("USB Mic", "WASAPI", "failed", raw)
        saved = dlg.test_history[0]["error_detail"]
        self.assertNotIn("DrSecret", saved)
        self.assertIn(r"C:\Users\[USER]" + "\\", saved)
        self.assertTrue(saved.endswith("..."))
        self.assertLessEqual(len(saved), mic_dialog_ctk.MAX_ERROR_DETAIL_LEN + 3)


class TestDictDialogHardening(unittest.TestCase):
    def test_init_load_failure_withdraws_and_releases_grab_before_error(self):
        parent = MagicMock()
        cm = MagicMock()
        cm.load_dictionary.side_effect = RuntimeError(r"cannot read C:\Users\DrSecret\dictionary.json")
        events = []

        def record(name):
            def _fn(*args, **kwargs):
                events.append((name, args, kwargs))
            return _fn

        with patch.object(dict_dialog_ctk, "setup_logger", return_value=MagicMock()), \
             patch.object(dict_dialog_ctk.ctk.CTkToplevel, "__init__", return_value=None), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "title"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "geometry"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "minsize"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "iconbitmap"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "transient"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "grab_set"), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "withdraw", side_effect=record("withdraw")), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "grab_release", side_effect=record("grab_release")), \
             patch.object(dict_dialog_ctk.DictionarySettingsDialog, "destroy", side_effect=record("destroy")), \
             patch.object(dict_dialog_ctk.messagebox, "showerror", side_effect=record("showerror")):
            dict_dialog_ctk.DictionarySettingsDialog(parent=parent, config_manager=cm)

        names = [e[0] for e in events]
        self.assertEqual(names, ["withdraw", "grab_release", "showerror", "destroy"])
        err_msg = events[2][1][1]
        self.assertNotIn("DrSecret", err_msg)
        self.assertIs(events[2][2].get("parent"), parent)

    def test_on_tree_select_preserves_custom_category(self):
        dlg = dict_dialog_ctk.DictionarySettingsDialog.__new__(dict_dialog_ctk.DictionarySettingsDialog)
        dlg.var_dict_enabled = MagicMock(get=MagicMock(return_value=True))
        dlg.tree_terms = MagicMock()
        dlg.tree_terms.selection.return_value = ("0",)
        dlg.terms = [{"canonical": "第一病院", "readings": ["だいいちびょういん"], "category": "病院名"}]
        dlg.entry_canonical = MagicMock()
        dlg.entry_readings = MagicMock()
        dlg.combo_category = MagicMock()
        dlg.btn_add_or_update = MagicMock()
        dlg.btn_delete_term = MagicMock()
        dlg._on_tree_select(None)
        dlg.combo_category.set.assert_called_once_with("病院名")

    def test_non_dict_terms_and_invalid_selection_id_are_safe(self):
        dlg = dict_dialog_ctk.DictionarySettingsDialog.__new__(dict_dialog_ctk.DictionarySettingsDialog)
        dlg.terms = ["corrupt", {"canonical": "ロキソニン", "readings": ["ろきそにん"], "category": "薬品名"}]
        dlg.tree_terms = MagicMock()
        dlg.tree_terms.get_children.return_value = ()
        dlg.lbl_terms_count = MagicMock()
        serialized = dlg._serialize_state(True, "inst", dlg.terms)
        self.assertIn("ロキソニン", serialized)
        dlg._refresh_terms_table()
        dlg.tree_terms.insert.assert_called_once()
        dlg.lbl_terms_count.configure.assert_called_with(text="登録件数: 1 件")

        dlg.tree_terms.selection.return_value = ("not-an-int",)
        dlg.delete_selected_term()


class TestPromptDialogHardening(unittest.TestCase):
    def test_init_load_failure_is_fail_closed_with_withdraw_before_error(self):
        parent = MagicMock()
        cm = MagicMock()
        cm.load_soap_instructions.side_effect = OSError(r"denied C:\Users\DrSecret\soap_instructions.txt")
        events = []

        def record(name):
            def _fn(*args, **kwargs):
                events.append((name, args, kwargs))
            return _fn

        with patch.object(prompt_dialog_ctk, "setup_logger", return_value=MagicMock()), \
             patch.object(prompt_dialog_ctk.ctk.CTkToplevel, "__init__", return_value=None), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "title"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "geometry"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "minsize"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "iconbitmap"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "transient"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "grab_set"), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "withdraw", side_effect=record("withdraw")), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "grab_release", side_effect=record("grab_release")), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "destroy", side_effect=record("destroy")), \
             patch.object(prompt_dialog_ctk.PromptSettingsDialog, "_create_widgets") as mock_widgets, \
             patch.object(prompt_dialog_ctk.messagebox, "showerror", side_effect=record("showerror")):
            prompt_dialog_ctk.PromptSettingsDialog(parent=parent, config_manager=cm)

        mock_widgets.assert_not_called()
        self.assertEqual([e[0] for e in events], ["withdraw", "grab_release", "showerror", "destroy"])
        self.assertNotIn("DrSecret", events[2][1][1])
        self.assertIs(events[2][2].get("parent"), parent)

    def test_commit_blocks_partial_write_when_app_settings_corrupt(self):
        dlg = prompt_dialog_ctk.PromptSettingsDialog.__new__(prompt_dialog_ctk.PromptSettingsDialog)
        dlg.config_manager = MagicMock()
        dlg.config_manager.load_app_settings_with_status.return_value = ({}, AppSettingsStatus.CORRUPT, {})
        dlg.config_manager.is_app_settings_save_permitted.return_value = False
        dlg.logger = MagicMock()
        dlg.text_instructions = MagicMock()
        dlg.text_instructions.get.return_value = "新しい指示文"
        dlg.var_include_time = MagicMock()
        dlg.var_include_time.get.return_value = False
        dlg.initial_instructions = "元の指示文"
        dlg.initial_include_time = True
        dlg.on_settings_saved = None

        with patch.object(prompt_dialog_ctk.messagebox, "showerror") as mock_err:
            ok = dlg._commit_settings_to_storage()

        self.assertFalse(ok)
        mock_err.assert_called_once()
        dlg.config_manager.save_soap_instructions.assert_not_called()
        dlg.config_manager.save_app_settings.assert_not_called()

    def test_commit_skips_app_settings_save_when_checkbox_unchanged(self):
        dlg = prompt_dialog_ctk.PromptSettingsDialog.__new__(prompt_dialog_ctk.PromptSettingsDialog)
        dlg.config_manager = MagicMock()
        dlg.logger = MagicMock()
        dlg.text_instructions = MagicMock()
        dlg.text_instructions.get.return_value = "更新後プロンプト"
        dlg.var_include_time = MagicMock()
        dlg.var_include_time.get.return_value = True
        dlg.initial_instructions = "元プロンプト"
        dlg.initial_include_time = True
        dlg.on_settings_saved = MagicMock()

        ok = dlg._commit_settings_to_storage()

        self.assertTrue(ok)
        dlg.config_manager.save_soap_instructions.assert_called_once_with("更新後プロンプト")
        dlg.config_manager.save_app_settings.assert_not_called()
        dlg.on_settings_saved.assert_called_once()


if __name__ == "__main__":
    unittest.main()
