"""
Unit tests for Microphone Settings Dialog (mic_dialog_ctk.py) and
Microphone Integration in MeSA permissive (Python 3.14 / Windows x64).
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

import sounddevice as sd
from config_manager import ConfigManager
from audio_recorder import AudioRecorder, DeviceUnavailableError
from mic_dialog_ctk import MicrophoneSettingsDialog, filter_test_history_against_devices
from main import MeSAPrototypeApp


# Mock device data
MOCK_APIS = [
    {"name": "MME", "devices": [0, 1, 2]},
    {"name": "Windows DirectSound", "devices": [3, 4]},
    {"name": "Windows WASAPI", "devices": [5, 6]},
]

MOCK_DEVICES = [
    {"name": "Microsoft サウンド マッパー - Input", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 44100.0},
    {"name": "マイク (USB PnP Sound Device)", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0},
    {"name": "スピーカー (Realtek High Definition Audio)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0},
    {"name": "プライマリ サウンド キャプチャ ドライバー", "hostapi": 1, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 44100.0},
    {"name": "マイク (USB PnP Sound Device)", "hostapi": 1, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0},
    {"name": "マイク (USB PnP Sound Device)", "hostapi": 2, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0},
    {"name": "スピーカー (Realtek Audio)", "hostapi": 2, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0},
]


class TestMicrophoneSettings(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.cm = ConfigManager()
        self.patcher_ctk_color = patch("customtkinter.windows.ctk_tk.CTk._windows_set_titlebar_color")
        self.patcher_top_color = patch("customtkinter.windows.ctk_toplevel.CTkToplevel._windows_set_titlebar_color")
        self.patcher_ctk_color.start()
        self.patcher_top_color.start()

    def tearDown(self):
        try:
            self.patcher_top_color.stop()
            self.patcher_ctk_color.stop()
        except Exception:
            pass
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_01_device_enumeration_and_display(self, mock_apis, mock_devs):
        """利用可能な入力デバイスのみが正しく列挙され、出力専用デバイスが除外されることを確認"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 0番目は ★ (既定のマイク)
        self.assertEqual(dialog.device_items[0]["label"], "★ (既定のマイク)")
        self.assertIsNone(dialog.device_items[0]["name"])

        # 入力チャンネル > 0 のデバイスのみ含まれること (MOCK_DEVICES 7件中 5件が入力可 + 既定 = 6件)
        self.assertEqual(len(dialog.device_items), 6)

        # スピーカーなどの出力専用が含まれていないことを確認
        for item in dialog.device_items:
            self.assertNotIn("スピーカー", item.get("name") or "")

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_02_save_and_reload_microphone_setting(self, mock_apis, mock_devs):
        """マイク設定の保存と再起動後の再読込が正しく行われることを確認"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # WASAPI の USB マイクを選択してアクティブに設定
        target_item = None
        for item in dialog.device_items:
            if item.get("name") == "マイク (USB PnP Sound Device)" and item.get("hostapi") == "Windows WASAPI":
                target_item = item
                break
        self.assertIsNotNone(target_item)

        dialog.combo_mic_var.set(target_item["label"])
        dialog.set_as_active_mic()
        saved = dialog._save_mic_settings_to_storage()
        self.assertTrue(saved)
        dialog.destroy()

        # app_settings.json の永続化内容を確認
        settings = self.cm.load_app_settings()
        self.assertEqual(settings.get("input_device"), "マイク (USB PnP Sound Device)")
        self.assertEqual(settings.get("input_hostapi"), "Windows WASAPI")

        # 再度ダイアログを開き、初期選択が保存されたデバイス（★付き）になっていることを確認
        dialog2 = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog2.withdraw()
        self.assertIn("★ マイク (USB PnP Sound Device)", dialog2.combo_mic_var.get())
        dialog2.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_03_reset_to_default_mic(self, mock_apis, mock_devs):
        """「既定のマイクに戻す」操作で設定が None に初期化・保存されることを確認"""
        # 事前にマイクを設定
        self.cm.save_mic_settings("マイク (USB PnP Sound Device)", "MME", [])

        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        self.assertNotEqual(dialog.combo_mic_var.get(), "(既定のマイク)")

        # 既定に戻すボタン押下
        dialog._on_reset_to_default_mic()
        self.assertEqual(dialog.combo_mic_var.get(), "★ (既定のマイク)")

        dialog._save_mic_settings_to_storage()
        dialog.destroy()

        settings = self.cm.load_app_settings()
        self.assertIsNone(settings.get("input_device"))
        self.assertIsNone(settings.get("input_hostapi"))

    @patch("sounddevice.query_devices", return_value=[MOCK_DEVICES[0]])  # サウンドマッパーのみ
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_04_saved_device_missing_warning(self, mock_apis, mock_devs):
        """保存されていたUSBマイクが未接続の場合に警告表示され、勝手に別マイクへ差し替わらないことを確認"""
        self.cm.save_mic_settings("取り外されたUSBマイク", "Windows WASAPI", [])

        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        self.assertTrue(dialog.saved_device_missing)
        self.assertIn("⚠️ [未接続]", dialog.combo_mic_var.get())
        self.assertIn("接続エラー", dialog.lbl_mic_status.cget("text"))

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=[])
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_05_zero_input_devices_handling(self, mock_apis, mock_devs):
        """入力デバイスが0件の場合でもクラッシュせず、既定マイク選択肢で安全に動作すること"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        self.assertEqual(len(dialog.device_items), 1)
        self.assertEqual(dialog.device_items[0]["label"], "★ (既定のマイク)")
        dialog.destroy()

    @patch("sounddevice.query_devices", side_effect=RuntimeError("PortAudio initialization failed"))
    def test_06_device_query_exception_safe_fallback(self, mock_query):
        """デバイス列挙で例外が発生してもアプリがクラッシュせず安全にフォールバックすること"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        self.assertEqual(len(dialog.device_items), 1)
        self.assertEqual(dialog.device_items[0]["label"], "★ (既定のマイク)")
        dialog.destroy()

    def test_07_selected_device_passed_to_audio_recorder(self):
        """保存されたマイク設定が実際のメイン画面録音開始時に AudioRecorder へ渡されることを確認"""
        self.cm.save_mic_settings("マイク (USB PnP Sound Device)", "Windows WASAPI", [])

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()
        app.current_env = "TEST"

        with patch("keyring.get_password", return_value="dummy_key_for_test"), \
             patch.object(app, "_check_recording_readiness", return_value=(True, "", "", "")), \
             patch.object(app.recorder, "start_recording", return_value=True) as mock_start:
            app._on_record_start()
            mock_start.assert_called_once_with(
                device_name="マイク (USB PnP Sound Device)",
                hostapi_name="Windows WASAPI",
                env="TEST",
                key_info=app.active_key_info,
            )
        app.destroy()

    def test_08_device_unavailable_error_clean_abort(self):
        """未接続マイクでの録音開始時に DeviceUnavailableError を捕捉し、安全に中断すること"""
        self.cm.save_mic_settings("存在しないマイク", "Windows WASAPI", [])

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()
        app.current_env = "TEST"

        with patch("keyring.get_password", return_value="dummy_key_for_test"), \
             patch.object(app, "_check_recording_readiness", return_value=(True, "", "", "")), \
             patch("tkinter.messagebox.showerror") as mock_err:
            app._on_record_start()
            mock_err.assert_called_once()
            self.assertIn("マイク", mock_err.call_args[0][0])
            self.assertFalse(app.is_recording)

        app.destroy()

    def test_09_recording_active_blocks_mic_settings_dialog(self):
        """録音中にマイク設定ダイアログを開こうとした場合、警告を発して起動を拒否すること"""
        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()
        app.is_recording = True

        with patch("tkinter.messagebox.showwarning") as mock_warn:
            app._on_open_mic_dialog()
            mock_warn.assert_called_once()
            self.assertIn("録音中", mock_warn.call_args[0][0])

        app.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_10_failed_mic_warning_on_save(self, mock_apis, mock_devs):
        """過去に「失敗」と記録されたマイクをアクティブ設定しようとした際、安全警告ダイアログが表示されること"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 失敗マイクとして記録
        dialog._record_test_result("マイク (USB PnP Sound Device)", "MME", "failed", "雑音多数")

        # 該当マイクを選択
        for item in dialog.device_items:
            if item.get("name") == "マイク (USB PnP Sound Device)" and item.get("hostapi") == "MME":
                dialog.combo_mic_var.set(item["label"])
                dialog._current_item = item
                break

        # 警告ダイアログで「いいえ」を選択した場合、アクティブ化が中断されること
        with patch("tkinter.messagebox.askyesno", return_value=False) as mock_ask:
            dialog.set_as_active_mic()
            mock_ask.assert_called_once()
            self.assertNotEqual(dialog.saved_mic, "マイク (USB PnP Sound Device)")

        # 警告ダイアログで「はい」を選択した場合、設定されること
        with patch("tkinter.messagebox.askyesno", return_value=True) as mock_ask:
            dialog.set_as_active_mic()
            self.assertEqual(dialog.saved_mic, "マイク (USB PnP Sound Device)")

        dialog.destroy()

    def test_11_shared_credential_ref_protected_on_profile_delete(self):
        """同一 credential_ref を複数プロファイルが参照している場合、片方を削除しても資格情報が破棄されないことを確認"""
        from profile_dialog_ctk import ProfileSettingsDialog

        profiles = [
            {
                "id": "p1",
                "name": "Profile 1",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "shared_ref_12345",
                "project_id": "",
                "is_active": True,
            },
            {
                "id": "p2",
                "name": "Profile 2 (Shared Ref)",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "shared_ref_12345",  # SHARED!
                "project_id": "",
                "is_active": False,
            },
        ]
        self.cm.save_profiles(profiles)

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog._w = ".dummy"
        dialog.profiles = list(profiles)
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}
        dialog.config_manager = self.cm
        dialog._refresh_profile_list = MagicMock()
        mock_lb = MagicMock()
        mock_lb.curselection.return_value = (0,)
        dialog.profile_listbox = mock_lb

        # Profile 1 (インデックス 0) を削除
        with patch("tkinter.messagebox.askyesno", return_value=True):
            dialog.delete_profile()

        # shared_ref_12345 は Profile 2 に残っているため、pending_delete_credentials に入っていないこと
        self.assertNotIn("shared_ref_12345", dialog.pending_delete_credentials)
        self.assertEqual(len(dialog.profiles), 1)
        self.assertEqual(dialog.profiles[0]["id"], "p2")

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_12_selection_change_purges_temp_files_and_disables_playback(self, mock_apis, mock_devs):
        """マイク選択変更時に前回のテスト録音ファイルが即座に削除され、再生ボタンが無効化されることを確認"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # ダミーのテスト音声ファイルを作成
        dummy_test_path = os.path.join(dialog.temp_dir, "test_temp_mic_12345678.wav")
        with open(dummy_test_path, "wb") as f:
            f.write(b"RIFFdummydata")
        dialog.test_audio_path = dummy_test_path
        dialog.btn_play_test.configure(state="normal")
        self.assertTrue(os.path.exists(dummy_test_path))

        # マイク選択を変更
        dialog._on_mic_selection_changed("マイク (USB PnP Sound Device) [MME]")

        # 前回のテスト音声ファイルが即時削除され、パスがクリアされ、ボタンが無効化されていること
        self.assertFalse(os.path.exists(dummy_test_path))
        self.assertIsNone(dialog.test_audio_path)
        self.assertEqual(dialog.btn_play_test.cget("state"), "disabled")

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_13_dropdown_item_colors_and_tight_geometry(self, mock_apis, mock_devs):
        """ドロップダウンメニューのアイテム色（緑/黄/赤/灰）および余白が引き締められたウィンドウサイズを確認"""
        # 1件を動作確認済み、1件を失敗として設定
        settings = self.cm.load_app_settings()
        settings["test_history"] = [
            {"name": "マイク (USB PnP Sound Device)", "hostapi": "Windows WASAPI", "status": "verified"},
            {"name": "マイク (USB PnP Sound Device)", "hostapi": "MME", "status": "failed"},
        ]
        self.cm.save_app_settings(settings)

        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # ウィンドウサイズが 620x365 (3段ボタン配置と再検出ボタンに対応したサイズ) であること
        self.assertIn("620x365", dialog.geometry())

        # ドロップダウンメニューの色設定を検証
        menu = dialog.combo_mic._dropdown_menu
        # 0番目: 既定のマイク (灰: #757575)
        self.assertEqual(str(menu.entrycget(0, "foreground")), "#757575")

        # 動作確認済みアイテム (緑: #00a854)、未確認 (黄: #b8860b)、失敗 (赤: #f8312f)
        found_verified = False
        found_unverified = False
        found_failed = False
        for idx, item in enumerate(dialog.device_items):
            fg = str(menu.entrycget(idx, "foreground"))
            if item.get("status_key") == "verified":
                self.assertEqual(fg, "#00a854")
                found_verified = True
            elif item.get("status_key") == "failed":
                self.assertEqual(fg, "#f8312f")
                found_failed = True
            elif item.get("status_key") == "unverified":
                self.assertEqual(fg, "#b8860b")
                found_unverified = True

        self.assertTrue(found_verified)
        self.assertTrue(found_failed)
        self.assertTrue(found_unverified)

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_14_verify_does_not_switch_mic_and_set_active_moves_star(self, mock_apis, mock_devs):
        """動作確認OKボタンがマイク切替を行わず、録音で使用するボタンで★が移動・即時保存されることを確認"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 初期状態: 既定のマイクがアクティブ
        self.assertIsNone(dialog.saved_mic)
        self.assertEqual(dialog.combo_mic_var.get(), "★ (既定のマイク)")
        self.assertEqual(dialog.btn_set_active.cget("text"), "★ 既定のマイクで録音中")
        self.assertEqual(dialog.btn_refresh_devices.cget("text"), "再検出")

        # USBマイク(WASAPI)を選択
        target_item = None
        for item in dialog.device_items:
            if item.get("name") == "マイク (USB PnP Sound Device)" and item.get("hostapi") == "Windows WASAPI":
                target_item = item
                break
        self.assertIsNotNone(target_item)
        dialog.combo_mic_var.set(target_item["label"])
        dialog._current_item = target_item
        dialog._update_mic_status_label()

        # 選択直後は未アクティブのため「★ このマイクを録音で使用する」
        self.assertEqual(dialog.btn_set_active.cget("text"), "★ このマイクを録音で使用する")

        # 音声確認OKボタンを押下 -> 動作確認済みになるが、通常録音マイクは切り替わらない
        with patch("tkinter.messagebox.showinfo") as mock_info:
            dialog.mark_mic_verified()
            # ポップアップメッセージは出ないこと
            mock_info.assert_not_called()

        self.assertIsNone(dialog.saved_mic)  # アクティブマイクは依然として規定のまま
        self.assertIn("[確認済]", dialog.combo_mic_var.get())
        self.assertNotIn("★", dialog.combo_mic_var.get())  # まだ★は付かない

        # 「★ このマイクを録音で使用する」を押下
        dialog.set_as_active_mic()
        self.assertEqual(dialog.saved_mic, "マイク (USB PnP Sound Device)")
        self.assertEqual(dialog.saved_api, "Windows WASAPI")
        self.assertIn("★", dialog.combo_mic_var.get())
        self.assertEqual(dialog.btn_set_active.cget("text"), "★ このマイクで録音中")
        self.assertTrue(dialog.is_dirty())

        # 設定保存を実行して初めてファイルに反映されること
        dialog.save_settings_in_place()
        self.assertFalse(dialog.is_dirty())
        saved = self.cm.load_app_settings()
        self.assertEqual(saved.get("input_device"), "マイク (USB PnP Sound Device)")
        self.assertEqual(saved.get("input_hostapi"), "Windows WASAPI")

        # 既定のマイクを選択し直す -> 「★ 既定のマイクを録音に使用する」
        default_item = dialog.device_items[0]
        dialog.combo_mic_var.set(default_item["label"])
        dialog._current_item = default_item
        dialog._update_mic_status_label()
        self.assertEqual(dialog.btn_set_active.cget("text"), "★ 既定のマイクを録音に使用する")

        # 「★ 既定のマイクを録音に使用する」を押下
        dialog.set_as_active_mic()
        self.assertIsNone(dialog.saved_mic)
        self.assertEqual(dialog.btn_set_active.cget("text"), "★ 既定のマイクで録音中")
        self.assertTrue(dialog.is_dirty())

        dialog.save_settings_in_place()
        self.assertFalse(dialog.is_dirty())
        saved2 = self.cm.load_app_settings()
        self.assertIsNone(saved2.get("input_device"))

        dialog.destroy()

    def test_15_main_window_mic_indicator_and_recording_lock(self):
        """メイン画面のマイク表示インジケーター(2行表示)および録音中の全設定メニュー・ボタンのグレーアウト確認"""
        self.cm.save_mic_settings("マイク (USB PnP Sound Device)", "Windows WASAPI", [
            {"name": "マイク (USB PnP Sound Device)", "hostapi": "Windows WASAPI", "status": "verified"}
        ])

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()

        # 1. メイン画面のマイク表示インジケーター確認 (1行目: マイク名、2行目: ホストAPI)
        self.assertTrue(hasattr(app, "lbl_main_mic_name"))
        self.assertTrue(hasattr(app, "lbl_main_mic_api"))
        self.assertTrue(hasattr(app, "main_mic_canvas"))
        self.assertIn("マイク (USB PnP Sound", app.lbl_main_mic_name.cget("text"))
        self.assertIn("Windows WASAPI", app.lbl_main_mic_api.cget("text"))

        # 2. 録音開始時の全設定ボタン・操作ボタンの無効化確認
        with patch("keyring.get_password", return_value="dummy_key_for_test"), \
             patch.object(app, "_check_recording_readiness", return_value=(True, "", "", "")), \
             patch.object(app.recorder, "start_recording", return_value=True):
            app._on_record_start()
            self.assertTrue(app.is_recording)

            # 4つの設定メニューボタンがすべて disabled
            self.assertEqual(len(app.settings_buttons), 4)
            for btn in app.settings_buttons:
                self.assertEqual(btn.cget("state"), "disabled")

            # 削除・送信・再生ボタンも disabled
            self.assertEqual(app.btn_delete_selected.cget("state"), "disabled")
            self.assertEqual(app.btn_send_external.cget("state"), "disabled")
            self.assertEqual(app.btn_play_selected.cget("state"), "disabled")

            # 録音中に各設定ダイアログを開こうとしても警告が出て拒否されること
            with patch("tkinter.messagebox.showwarning") as mock_warn:
                app._on_open_mic_dialog()
                mock_warn.assert_called()
                mock_warn.reset_mock()

                app._on_open_prompt_dialog()
                mock_warn.assert_called()
                mock_warn.reset_mock()

                app._on_open_dict_dialog()
                mock_warn.assert_called()
                mock_warn.reset_mock()

                app._on_open_profile_dialog()
                mock_warn.assert_called()

        # 3. 録音停止時のボタン復帰確認
        with patch.object(app.recorder, "stop_recording", return_value={"duration": 3.0, "filepath": "", "filename": "dummy.wav"}):
            app._on_record_stop()
            self.assertFalse(app.is_recording)
            for btn in app.settings_buttons:
                self.assertEqual(btn.cget("state"), "normal")
            self.assertEqual(app.btn_start_record.cget("state"), "normal")

        app.destroy()

    def test_16_recording_stream_loss_detection_and_preservation(self):
        """B-07: 録音中にUSB抜去・ストリーム停止を検知した際の緊急確定保存とUI復帰確認"""
        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()

        with patch("keyring.get_password", return_value="dummy_key_for_test"), \
             patch.object(app, "_check_recording_readiness", return_value=(True, "", "", "")), \
             patch.object(app.recorder, "start_recording", return_value=True):
            app._on_record_start()
            self.assertTrue(app.is_recording)

            # ストリーム異常（USB抜去）をシミュレート
            with patch.object(app.recorder, "check_stream_health", return_value=False), \
                 patch.object(app.recorder, "stop_recording", return_value={"duration": 2.5, "filepath": "saved.wav", "filename": "saved.wav"}), \
                 patch("tkinter.messagebox.showerror") as mock_err:

                app._poll_vu_queue()

                # 録音状態が直ちに解除されていること
                self.assertFalse(app.is_recording)
                # タイマーが00:00に戻っていること
                self.assertEqual(app.lbl_timer.cget("text"), "00:00")
                # エラーメッセージが表示されたこと
                mock_err.assert_called_once()
                self.assertIn("マイク切断", mock_err.call_args[0][0])
                # ボタンが通常状態に復帰していること
                self.assertEqual(app.btn_start_record.cget("state"), "normal")
                for btn in app.settings_buttons:
                    self.assertEqual(btn.cget("state"), "normal")

        app.destroy()

    @patch("sounddevice.query_devices")
    @patch("sounddevice.query_hostapis")
    def test_17_unsaved_mic_changes_discard_modal_protection(self, mock_apis, mock_devs):
        """マイク選択変更後に未保存で閉じた場合の破棄確認モーダル保護と元マイク復帰の検証"""
        mock_apis.return_value = [{"name": "MME"}, {"name": "Windows WASAPI"}]
        mock_devs.return_value = [
            {"name": "マイクA (USB)", "hostapi": 1, "max_input_channels": 2, "default_samplerate": 48000},
            {"name": "マイクB (USB)", "hostapi": 1, "max_input_channels": 2, "default_samplerate": 48000},
        ]
        # 初期状態: マイクAを設定
        self.cm.save_mic_settings("マイクA (USB)", "Windows WASAPI", [])

        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()
        self.assertEqual(dialog.initial_saved_mic, "マイクA (USB)")
        self.assertEqual(dialog.saved_mic, "マイクA (USB)")
        self.assertFalse(dialog.is_dirty())

        # 1. プルダウンでマイクBを選んだだけ（「使用する」は押さない）
        item_b = next(it for it in dialog.device_items if it.get("name") == "マイクB (USB)")
        dialog.combo_mic_var.set(item_b["label"])
        dialog._current_item = item_b
        # まだ dirty ではない（モーダルは出ずにそのまま閉じられるべき）
        self.assertFalse(dialog.is_dirty())

        # 2. 「★ このマイクを録音で使用する」を押下 -> 未保存変更状態 (dirty) になる
        dialog.set_as_active_mic()
        self.assertEqual(dialog.saved_mic, "マイクB (USB)")
        self.assertTrue(dialog.is_dirty())

        # 3. 未保存状態で「保存せずに閉じる」を押す -> キャンセル（いいえ）を選択
        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask:
            dialog.cancel_and_close()
            mock_ask.assert_called_once()
            # 破棄を拒否したのでダイアログは閉じず、dirty のまま
            self.assertFalse(dialog._is_closing)
            self.assertTrue(dialog.is_dirty())

        # 4. 未保存状態で「保存せずに閉じる」を押し、破棄を承認（はい）
        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask:
            dialog.cancel_and_close()
            mock_ask.assert_called_once()
            # 元の設定マイクAに戻ること
            self.assertEqual(dialog.saved_mic, "マイクA (USB)")

        # 設定ファイルはマイクAのまま保全されていること
        saved = self.cm.load_app_settings()
        self.assertEqual(saved.get("input_device"), "マイクA (USB)")
        dialog.destroy()

    @patch("sounddevice.query_devices")
    @patch("sounddevice.query_hostapis")
    def test_18_cleanup_keeps_existing_and_removes_unplugged(self, mock_apis, mock_devs):
        """要件1 & 2: 接続中のマイクの履歴は保持され、取り外されたマイクの履歴は自動整理されること"""
        mock_apis.return_value = [{"name": "MME"}, {"name": "Windows WASAPI"}]
        mock_devs.return_value = [
            {"name": "マイクA (USB)", "hostapi": 0, "max_input_channels": 1},
        ]
        history = [
            {"name": "マイクA (USB)", "hostapi": "MME", "status": "verified"},
            {"name": "マイクB (Unplugged)", "hostapi": "MME", "status": "verified"},
        ]
        self.cm.save_app_settings({
            "input_device": "マイクA (USB)",
            "input_hostapi": "MME",
            "test_history": history,
            "include_consultation_time": True,
        })
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # マイクAは保持、マイクBは削除されていること
        self.assertEqual(len(dialog.test_history), 1)
        self.assertEqual(dialog.test_history[0]["name"], "マイクA (USB)")

        saved = self.cm.load_app_settings()
        self.assertEqual(len(saved["test_history"]), 1)
        self.assertEqual(saved["test_history"][0]["name"], "マイクA (USB)")
        dialog.destroy()

    @patch("sounddevice.query_devices")
    @patch("sounddevice.query_hostapis")
    def test_19_cleanup_distinguishes_same_name_different_hostapi(self, mock_apis, mock_devs):
        """要件3: 同名マイクでもHost APIが異なる場合は別項目として照合されること"""
        mock_apis.return_value = [{"name": "MME"}, {"name": "Windows DirectSound"}]
        mock_devs.return_value = [
            # DirectSound版のみ接続中、MME版は未接続とする
            {"name": "マイク (USB PnP Sound Device)", "hostapi": 1, "max_input_channels": 1},
        ]
        history = [
            {"name": "マイク (USB PnP Sound Device)", "hostapi": "MME", "status": "verified"},
            {"name": "マイク (USB PnP Sound Device)", "hostapi": "Windows DirectSound", "status": "verified"},
        ]
        self.cm.save_app_settings({
            "input_device": None,
            "input_hostapi": None,
            "test_history": history,
            "include_consultation_time": True,
        })
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # DirectSound版のみ保持され、MME版は削除されていること
        self.assertEqual(len(dialog.test_history), 1)
        self.assertEqual(dialog.test_history[0]["hostapi"], "Windows DirectSound")
        dialog.destroy()

    @patch("sounddevice.query_devices", side_effect=RuntimeError("PortAudio query failed"))
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_20_cleanup_skipped_on_enumeration_exception(self, mock_apis, mock_devs):
        """要件4: デバイス列挙が例外で失敗した場合、誤削除を防ぐため履歴は一切削除されないこと"""
        history = [
            {"name": "マイクA (USB)", "hostapi": "MME", "status": "verified"},
            {"name": "マイクB (USB)", "hostapi": "MME", "status": "verified"},
        ]
        self.cm.save_app_settings({
            "input_device": None,
            "input_hostapi": None,
            "test_history": history,
            "include_consultation_time": True,
        })
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 列挙失敗時は履歴がそのまま維持されること
        self.assertEqual(len(dialog.test_history), 2)
        saved = self.cm.load_app_settings()
        self.assertEqual(len(saved["test_history"]), 2)
        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=[])
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_21_cleanup_handles_zero_input_devices_cleanly(self, mock_apis, mock_devs):
        """要件5: 正常に取得した入力デバイスが0件の場合、履歴が整理されること"""
        history = [
            {"name": "マイクA (USB)", "hostapi": "MME", "status": "verified"},
        ]
        self.cm.save_app_settings({
            "input_device": None,
            "input_hostapi": None,
            "test_history": history,
            "include_consultation_time": True,
        })
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 0件の正常取得結果により、未接続履歴が整理されて0件になること
        self.assertEqual(len(dialog.test_history), 0)
        saved = self.cm.load_app_settings()
        self.assertEqual(len(saved["test_history"]), 0)
        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=[])
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_22_input_device_and_hostapi_preserved_when_unplugged(self, mock_apis, mock_devs):
        """要件6: input_device と input_hostapi は、該当デバイスが未接続でも絶対に削除・変更されないこと"""
        self.cm.save_app_settings({
            "input_device": "重要マイク (USB)",
            "input_hostapi": "Windows WASAPI",
            "test_history": [{"name": "重要マイク (USB)", "hostapi": "Windows WASAPI", "status": "verified"}],
            "include_consultation_time": True,
        })
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        # 履歴は削除されても、選択マイク設定は保持されていること
        saved = self.cm.load_app_settings()
        self.assertEqual(saved.get("input_device"), "重要マイク (USB)")
        self.assertEqual(saved.get("input_hostapi"), "Windows WASAPI")
        self.assertEqual(dialog.saved_mic, "重要マイク (USB)")
        self.assertEqual(dialog.saved_api, "Windows WASAPI")
        dialog.destroy()

    @patch("sounddevice.query_devices")
    @patch("sounddevice.query_hostapis")
    def test_23_no_save_when_no_deletions(self, mock_apis, mock_devs):
        """要件7: 履歴の削除がなければ設定ファイルを書き換えない（save_app_settingsが呼ばれない）こと"""
        mock_apis.return_value = [{"name": "MME"}]
        mock_devs.return_value = [{"name": "マイクA", "hostapi": 0, "max_input_channels": 1}]
        self.cm.save_app_settings({
            "input_device": "マイクA",
            "input_hostapi": "MME",
            "test_history": [{"name": "マイクA", "hostapi": "MME", "status": "verified"}],
            "include_consultation_time": True,
        })
        with patch.object(self.cm, "save_app_settings", wraps=self.cm.save_app_settings) as mock_save:
            dialog = MicrophoneSettingsDialog(config_manager=self.cm)
            dialog.withdraw()
            mock_save.assert_not_called()
            dialog.destroy()

    @patch("sounddevice.query_devices")
    @patch("sounddevice.query_hostapis")
    def test_24_single_save_for_multiple_deletions(self, mock_apis, mock_devs):
        """要件8: 複数の履歴が削除される場合でも、保存処理は1回のみ実行されること"""
        mock_apis.return_value = [{"name": "MME"}]
        mock_devs.return_value = [{"name": "マイクA", "hostapi": 0, "max_input_channels": 1}]
        history = [
            {"name": "マイクA", "hostapi": "MME", "status": "verified"},
            {"name": "旧マイク1", "hostapi": "MME", "status": "verified"},
            {"name": "旧マイク2", "hostapi": "MME", "status": "verified"},
            {"name": "旧マイク3", "hostapi": "MME", "status": "verified"},
        ]
        self.cm.save_app_settings({
            "input_device": "マイクA",
            "input_hostapi": "MME",
            "test_history": history,
            "include_consultation_time": True,
        })
        with patch.object(self.cm, "save_app_settings", wraps=self.cm.save_app_settings) as mock_save:
            dialog = MicrophoneSettingsDialog(config_manager=self.cm)
            dialog.withdraw()
            # 3件削除されたが、保存はちょうど1回のみ
            self.assertEqual(mock_save.call_count, 1)
            self.assertEqual(len(dialog.test_history), 1)
            dialog.destroy()

    def test_25_no_arbitrary_count_limit_on_history(self):
        """要件9: 件数上限 (例: 20件) などによる機械的な削除が行われず、接続中なら多数でも全件保持されること"""
        # 50台のデバイスが接続されている状況
        available = {(f"マイク_{i}", "WASAPI") for i in range(50)}
        history = [{"name": f"マイク_{i}", "hostapi": "WASAPI", "status": "verified"} for i in range(50)]

        filtered, changed = filter_test_history_against_devices(history, available)
        self.assertFalse(changed)
        self.assertEqual(len(filtered), 50)

    def test_26_config_manager_audio_retention_days_abolition(self):
        """audio_retention_days がデフォルトから削除され、ファイルからも安全に除去されること"""
        # 1. デフォルト設定に audio_retention_days が含まれないこと
        settings = self.cm.load_app_settings()
        self.assertNotIn("audio_retention_days", settings)
        self.assertIn("include_consultation_time", settings)

        # 2. 既存ファイルに audio_retention_days が残っている場合の安全除去
        legacy_data = {
            "input_device": "マイク1",
            "input_hostapi": "MME",
            "test_history": [],
            "audio_retention_days": 3,
            "include_consultation_time": True,
            "custom_user_key": 12345
        }
        with open(self.cm.app_settings_path, "w", encoding="utf-8") as f:
            json.dump(legacy_data, f)

        # clean_audio_retention_days_from_file で当該キーのみ除去
        cleaned = self.cm.clean_audio_retention_days_from_file()
        self.assertTrue(cleaned)

        reloaded = self.cm.load_app_settings()
        self.assertNotIn("audio_retention_days", reloaded)
        self.assertEqual(reloaded["input_device"], "マイク1")
        self.assertEqual(reloaded["custom_user_key"], 12345)
        self.assertTrue(reloaded["include_consultation_time"])

        # 3. 破損したJSONファイルの場合、元ファイルを破壊しないこと
        with open(self.cm.app_settings_path, "w", encoding="utf-8") as f:
            f.write("{ INVALID JSON CONTENT")
        res = self.cm.clean_audio_retention_days_from_file()
        self.assertFalse(res)
        with open(self.cm.app_settings_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{ INVALID JSON CONTENT")

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_27_c21_save_mic_settings_failure_error_handling(self, mock_apis, mock_devs):
        """ISSUE-C21 (G4-08): マイク設定保存失敗時に例外を捕捉し、安全な固定文言エラーを表示して状態を維持すること"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        orig_initial_saved_mic = dialog.initial_saved_mic
        orig_initial_saved_api = dialog.initial_saved_api
        orig_initial_sel = dialog.initial_selection_index

        # 別のマイクを選択してアクティブに設定（変更状態 = dirty）
        target_item = dialog.device_items[1]
        dialog.combo_mic_var.set(target_item["label"])
        dialog.set_as_active_mic()
        self.assertTrue(dialog.is_dirty())

        mock_callback = MagicMock()
        dialog.on_settings_changed = mock_callback

        secret_err_detail = "OS error: disk full or locked at C:\\Windows\\System32\\fake_secret_path.json"
        with patch.object(self.cm, "save_mic_settings", side_effect=OSError(secret_err_detail)), \
             patch("mic_dialog_ctk.messagebox.showerror") as mock_err, \
             patch("tkinter.messagebox.showerror") as mock_native_err:
            result = dialog._save_mic_settings_to_storage()

            # 1. 戻り値が False であること
            self.assertFalse(result)

            # 2. ctk_messagebox.showerror が呼び出されたこと
            mock_err.assert_called_once()
            call_args, call_kwargs = mock_err.call_args
            title, msg = call_args[0], call_args[1]

            # 3. 表示内容が固定文言であり、生例外文字列や内部パスが露出していないこと
            self.assertEqual(title, "保存エラー")
            self.assertIn("マイク設定を保存できませんでした", msg)
            self.assertIn("設定ファイルの保存先やアクセス権を確認し、もう一度お試しください。", msg)
            self.assertNotIn("fake_secret_path", msg)
            self.assertNotIn("disk full", msg)
            self.assertNotIn("OSError", msg)
            self.assertEqual(call_kwargs.get("parent"), dialog)

            # 4. OSネイティブの messagebox は呼び出されていないこと
            mock_native_err.assert_not_called()

            # 5. on_settings_changed コールバックが呼び出されていないこと
            mock_callback.assert_not_called()

            # 6. initial_* の内部状態が更新されていないこと（保存成功時のみ更新される値が不変）
            self.assertEqual(dialog.initial_saved_mic, orig_initial_saved_mic)
            self.assertEqual(dialog.initial_saved_api, orig_initial_saved_api)
            self.assertNotEqual(dialog.initial_saved_mic, dialog.saved_mic)

            # 7. 未保存状態（is_dirty == True）が維持され、再試行可能なこと
            self.assertTrue(dialog.is_dirty())

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_28_c21_save_and_close_aborts_destruction_on_save_error(self, mock_apis, mock_devs):
        """ISSUE-C21: save_and_close 実行時に保存失敗した場合、ダイアログを閉じずに維持すること"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        target_item = dialog.device_items[1]
        dialog.combo_mic_var.set(target_item["label"])
        dialog.set_as_active_mic()

        with patch.object(self.cm, "save_mic_settings", side_effect=PermissionError("Permission denied")), \
             patch("mic_dialog_ctk.messagebox.showerror") as mock_err, \
             patch.object(dialog, "destroy", wraps=dialog.destroy) as mock_destroy:
            dialog.save_and_close()

            # エラー表示が行われ、destroy() は呼ばれていないこと
            mock_err.assert_called_once()
            mock_destroy.assert_not_called()
            self.assertTrue(dialog.winfo_exists())

        dialog.destroy()

    @patch("sounddevice.query_devices", return_value=MOCK_DEVICES)
    @patch("sounddevice.query_hostapis", return_value=MOCK_APIS)
    def test_29_c21_save_settings_in_place_skips_success_notification_on_error(self, mock_apis, mock_devs):
        """ISSUE-C21: save_settings_in_place 実行時に保存失敗した場合、保存完了ダイアログを表示しないこと"""
        dialog = MicrophoneSettingsDialog(config_manager=self.cm)
        dialog.withdraw()

        target_item = dialog.device_items[1]
        dialog.combo_mic_var.set(target_item["label"])
        dialog.set_as_active_mic()

        with patch.object(self.cm, "save_mic_settings", side_effect=IOError("I/O failure")), \
             patch("mic_dialog_ctk.messagebox.showerror") as mock_err, \
             patch("mic_dialog_ctk.messagebox.showinfo") as mock_info:
            # 例外が呼び出し元へ漏れずに安全に処理されること
            dialog.save_settings_in_place()

            mock_err.assert_called_once()
            mock_info.assert_not_called()

        dialog.destroy()

    def test_30_clean_audio_retention_days_no_op_when_key_absent(self):
        """テストA: 旧キーが存在しない正常ファイルに対し、clean_audio_retention_days_from_file が保存せず False を返すこと"""
        normal_data = {
            "input_device": "マイク正常",
            "input_hostapi": "Windows WASAPI",
            "test_history": [],
            "include_consultation_time": True,
            "custom_user_key": 9999
        }
        with open(self.cm.app_settings_path, "w", encoding="utf-8") as f:
            json.dump(normal_data, f)

        with patch.object(self.cm, "save_app_settings", wraps=self.cm.save_app_settings) as mock_save:
            res = self.cm.clean_audio_retention_days_from_file()
            self.assertFalse(res)
            mock_save.assert_not_called()

        # ファイル内容が不要に書き換えられていないこと
        reloaded = self.cm.load_app_settings()
        self.assertEqual(reloaded["input_device"], "マイク正常")
        self.assertEqual(reloaded["custom_user_key"], 9999)

    def test_31_clean_audio_retention_days_no_op_when_file_not_found(self):
        """テストB: 設定ファイルが存在しない場合、新規ファイルを作成せず False を返すこと"""
        if os.path.exists(self.cm.app_settings_path):
            os.remove(self.cm.app_settings_path)

        with patch.object(self.cm, "save_app_settings", wraps=self.cm.save_app_settings) as mock_save:
            res = self.cm.clean_audio_retention_days_from_file()
            self.assertFalse(res)
            mock_save.assert_not_called()

        self.assertFalse(os.path.exists(self.cm.app_settings_path))


if __name__ == "__main__":
    unittest.main()

