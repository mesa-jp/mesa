"""
MeSA Phase 2: M-03 仕様検証テストスイート
録音開始条件、PRODUCTION 音声自動削除廃止、一時ファイル管理、ローカル機能継続性の検証
"""

import os
import shutil
import tempfile
import unittest
import contextlib
from unittest.mock import patch, MagicMock

os.environ["MESA_TEST_MODE"] = "1"

from main import MeSAPrototypeApp
from audio_recorder import AudioRecorder
from config_manager import ConfigManager
from ai_client import Profile
from app_paths import get_temp_dir


class TestM03RecordingAndDeletionPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        cls.test_dir = tempfile.mkdtemp(prefix="test_m03_")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        cls.temp_dir = os.path.join(cls.test_dir, "temp")
        os.makedirs(cls.records_dir, exist_ok=True)
        os.makedirs(cls.temp_dir, exist_ok=True)
        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if hasattr(cls, "orig_localapp") and cls.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    @contextlib.contextmanager
    def _mock_healthy_vault(self):
        """テスト環境で鍵管理が正常な状態を一時的にモックし、終了時に厳格に復元"""
        orig_vault_status = getattr(self.app, "vault_status", None)
        orig_active_key = getattr(self.app, "active_key", None)
        orig_active_key_info = getattr(self.app, "active_key_info", None)
        self.app.vault_status = "HEALTHY"
        self.app.active_key = b"dummy_key_32bytes_0000000000000000"
        self.app.active_key_info = {"key_id": "test_key", "hmac_key": self.app.active_key}
        if self.app.vault_manager is None:
            self.app.vault_manager = MagicMock()
        try:
            with patch.object(self.app.vault_manager, "is_transmission_permitted", return_value=True):
                yield
        finally:
            self.app.vault_status = orig_vault_status
            self.app.active_key = orig_active_key
            self.app.active_key_info = orig_active_key_info

    @contextlib.contextmanager
    def _fake_input_stream_if_no_mic(self):
        """CI 等のマイク非搭載環境でも録音ポリシー試験を実行できるよう入力ストリームを補完"""
        import threading
        import time
        import numpy as np
        import sounddevice as sd

        try:
            sd.check_input_settings(channels=1, dtype="int16", samplerate=16000)
            has_in = True
        except Exception:
            has_in = False

        if has_in:
            yield
            return

        class _FakeM03InputStream:
            def __init__(self, samplerate=16000, channels=1, dtype="int16", device=None, callback=None, **_kwargs):
                self.samplerate = samplerate
                self.channels = channels
                self.callback = callback
                self.active = False
                self._thread = None

            def start(self):
                self.active = True
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

            def _run(self):
                chunk_frames = max(1, int(self.samplerate * 0.05))
                block = np.full((chunk_frames, self.channels), 100, dtype=np.int16)
                while self.active:
                    if self.callback:
                        try:
                            self.callback(block, chunk_frames, None, None)
                        except Exception:
                            pass
                    time.sleep(0.05)

            def stop(self):
                self.active = False
                if self._thread:
                    self._thread.join(timeout=1.0)
                    self._thread = None

            def close(self):
                self.stop()

        with patch("audio_recorder.sd.check_input_settings", return_value=None), \
             patch("audio_recorder.sd.InputStream", side_effect=lambda *a, **kw: _FakeM03InputStream(*a, **kw)):
            yield

    def setUp(self):
        # 既存ファイルのクリーンアップ
        for f in os.listdir(self.records_dir):
            try:
                os.remove(os.path.join(self.records_dir, f))
            except Exception:
                pass
        self.app.is_recording = False
        self.app.has_unsaved_soap = False
        self.app.current_env = "TEST"
        self.app.update()

    def _create_wav(self, filename: str, content: bytes = b"RIFF....WAVEfmt ....data....") -> str:
        p = os.path.join(self.records_dir, filename)
        with open(p, "wb") as f:
            f.write(content)
        return p

    def test_01_profile_dat_corruption_blocks_recording(self):
        """profiles.dat 破損・復号不能時に新規録音が明示的にブロックされること"""
        mock_cm = MagicMock()
        mock_cm.load_profiles_with_status.return_value = ([], "corrupt", {"error": "DPAPI decrypt failed"})

        with patch.object(self.app, "config_manager", mock_cm), \
             patch("main.messagebox.showerror") as mock_err:
            self.app._on_record_start()
            self.assertFalse(self.app.is_recording, "設定ファイル破損時は録音が開始されないこと")
            mock_err.assert_called_once()
            err_title, err_body = mock_err.call_args[0]
            self.assertIn("設定ファイル異常", err_title)
            self.assertIn("profiles.dat", err_body)

    def test_02_unconfigured_blocks_recording_no_fallback_to_test(self):
        """UNCONFIGURED 状態で録音が禁止され、TEST録音へフォールバックしないこと"""
        self.app.current_env = "UNCONFIGURED"

        with patch("main.messagebox.showerror") as mock_err:
            self.app._on_record_start()
            self.assertFalse(self.app.is_recording, "UNCONFIGURED では録音禁止")
            mock_err.assert_called_once()
            err_title, _ = mock_err.call_args[0]
            self.assertIn("接続環境未設定", err_title)

        # audio_recorder 単体でも UNCONFIGURED を渡すと ValueError が発生すること
        recorder = AudioRecorder(output_dir=self.records_dir)
        with self.assertRaises(ValueError):
            recorder.start_recording(env="UNCONFIGURED")

    def test_03_active_profile_env_mismatch_blocks_recording(self):
        """環境と選択中プロファイルの environment が不一致の場合に録音禁止されること"""
        self.app.current_env = "PRODUCTION"
        mismatched_p = Profile(
            id="test1", name="TestProfile", environment="TEST",
            provider="google_ai_studio", model="gemini-3.5-flash", region="",
            auth_type="api_key", credential_ref="ref1", is_active=True
        )
        with patch.object(self.app, "get_active_profile", return_value=mismatched_p), \
             patch("main.messagebox.showerror") as mock_err:
            self.app._on_record_start()
            self.assertFalse(self.app.is_recording)
            mock_err.assert_called_once()
            err_title, _ = mock_err.call_args[0]
            self.assertIn("環境不整合", err_title)

    def test_04_mesa_key_error_blocks_recording(self):
        """MESA署名鍵が利用不可のときに録音がブロックされること"""
        self.app.current_env = "TEST"
        valid_p = Profile(
            id="test1", name="TestProfile", environment="TEST",
            provider="google_ai_studio", model="gemini-3.5-flash-lite", region="",
            auth_type="api_key", credential_ref="ref1", is_active=True,
            api_verification_status="verified"
        )
        with patch.object(self.app, "get_active_profile", return_value=valid_p), \
             patch.object(self.app.vault_manager, "is_transmission_permitted", return_value=False), \
             patch("main.messagebox.showerror") as mock_err:
            self.app._on_record_start()
            self.assertFalse(self.app.is_recording)
            mock_err.assert_called_once()
            err_title, _ = mock_err.call_args[0]
            self.assertIn("鍵管理障害", err_title)

    def test_05_prod_missing_adc_blocks_recording_offline(self):
        """Phase E-4改定仕様: PRODUCTION環境でADC不在時も録音開始をブロックせずローカル録音可能、AI送信段階で安全停止し元音声を保持すること"""
        with self._mock_healthy_vault():
            self.app.current_env = "PRODUCTION"
            prod_p = Profile(
                id="prod1", name="ProdProfile", environment="PRODUCTION",
                provider="vertex_ai", model="gemini-3.5-flash", region="asia-northeast1",
                auth_type="adc", project_id="my-gcp-proj", credential_ref="", is_active=True,
                api_verification_status="verified"
            )
            with self._fake_input_stream_if_no_mic(), \
                 patch.object(self.app, "get_active_profile", return_value=prod_p), \
                 patch("google.auth.default") as mock_google_auth, \
                 patch("subprocess.check_output") as mock_subp, \
                 patch("main.messagebox.showerror") as mock_err:

                # 1. 録音開始時に google.auth.default や gcloud プロセス起動を行わないこと (ゼロ遅延・点滅回避)
                self.app._on_record_start()
                mock_google_auth.assert_not_called()
                mock_subp.assert_not_called()
                mock_err.assert_not_called()

                # 2. 録音が開始され、ローカル録音が可能であること
                self.assertTrue(self.app.is_recording)

                # 3. 録音停止してローカル録音を完了できること
                self.app._on_record_stop()
                self.assertFalse(self.app.is_recording)

            # 4. ADC認証が必要なAI送信段階では、ADC資格情報が不在・エラーの場合に安全停止すること
            wav_path = self._create_wav("20261022_120000-20261022_120500_PROD_11223344.wav")
            self.assertTrue(os.path.exists(wav_path))

            with patch("ai_client._load_authorized_user_credentials", side_effect=FileNotFoundError("ADCファイルが見つかりません")), \
                 patch.object(self.app, "get_active_profile", return_value=prod_p), \
                 patch("threading.Thread") as mock_thread:

                self.app.refresh_records_list()
                self.app.selected_record = os.path.basename(wav_path)
                self.app.selected_record_path = wav_path

                self.app._on_send_selected()
                if mock_thread.called:
                    target_func = mock_thread.call_args[1]["target"]
                    target_func()

            # 5. 送信失敗時も元WAVファイルが保護・保持されていること
            self.assertTrue(os.path.exists(wav_path), "ADC欠落による送信失敗時も元WAVは絶対に削除されず保護されること")

    def test_06_prod_invalid_region_blocks_recording(self):
        """PRODUCTION で国内リージョン違反の場合に録音禁止されること"""
        with self._mock_healthy_vault():
            self.app.current_env = "PRODUCTION"
            invalid_reg_p = Profile(
                id="prod1", name="ProdProfile", environment="PRODUCTION",
                provider="vertex_ai", model="gemini-3.5-flash", region="us-central1",
                auth_type="adc", project_id="my-gcp-proj", credential_ref="", is_active=True,
                api_verification_status="verified"
            )
            with patch.object(self.app, "get_active_profile", return_value=invalid_reg_p), \
                 patch("main.messagebox.showerror") as mock_err:
                self.app._on_record_start()
                self.assertFalse(self.app.is_recording)
                mock_err.assert_called_once()
                err_title, _ = mock_err.call_args[0]
                self.assertIn("リージョン制限違反", err_title)

    def test_07_test_missing_api_key_blocks_recording(self):
        """Phase 4/E-4改定仕様: TEST環境でAPIキー未設定時の警告モーダル分岐およびAI送信段階での安全停止"""
        with self._mock_healthy_vault():
            import wave
            self.app.current_env = "TEST"
            test_p = Profile(
                id="t1", name="TestProfile", environment="TEST",
                provider="google_ai_studio", model="gemini-3.5-flash-lite", region="",
                auth_type="api_key", credential_ref="ref_missing", is_active=True,
                api_verification_status="unverified"
            )
            with self._fake_input_stream_if_no_mic(), \
                 patch.object(self.app, "get_active_profile", return_value=test_p), \
                 patch("keyring.get_password", return_value=None), \
                 patch("main.messagebox.showerror") as mock_old_err, \
                 patch.object(self.app, "_show_connection_unverified_warning_modal") as mock_modal:

                # 1. 録音開始時: 旧方式の showerror ではなく警告モーダルが表示されること
                self.app._on_record_start()
                mock_old_err.assert_not_called()
                mock_modal.assert_called_once()
                self.assertFalse(self.app.is_recording, "モーダル表示直後は録音未開始であること")

                # 2. ユーザーが「録音中止」を選択した場合（callback_on_proceed を呼ばない）: 録音は開始されない
                self.assertFalse(self.app.is_recording)

                # 3. ユーザーが「注意して録音を続ける」を選択した場合 (コールバック呼び出し)
                callback = mock_modal.call_args[1]["callback_on_proceed"]
                callback()
                self.assertTrue(self.app.is_recording, "ユーザー承認により録音が開始されること")
                self.app._on_record_stop()
                self.assertFalse(self.app.is_recording)

            # 4. 録音完了後、APIキーが未登録のまま送信を試みた場合、送信段階でブロックされ元WAVが保護されること
            test_wav = os.path.join(self.records_dir, "20261022_140000-20261022_140100_TEST_99887766.wav")
            with wave.open(test_wav, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00" * 3200)
            self.assertTrue(os.path.exists(test_wav))

            with patch.object(self.app, "get_active_profile", return_value=test_p), \
                 patch.object(self.app, "_prompt_unsigned_consent", return_value=True), \
                 patch("keyring.get_password", return_value=None), \
                 patch("main.ctk_messagebox.show_error") as mock_ctk_err:

                self.app.refresh_records_list()
                self.app.selected_record = os.path.basename(test_wav)
                self.app.selected_record_path = test_wav

                self.app._on_send_selected()
                mock_ctk_err.assert_called_once()
                err_title = mock_ctk_err.call_args[0][0]
                self.assertIn("テスト認証エラー", err_title)
                self.assertTrue(os.path.exists(test_wav), "送信拒否時も元WAVは削除されず保持されること")

    def test_08_connection_unverified_warns_and_allows_proceed(self):
        """接続テスト未検証・失敗時、警告を表示した上で利用者の選択により録音続行できること"""
        with self._mock_healthy_vault():
            self.app.current_env = "TEST"
            test_p = Profile(
                id="t1", name="TestProfile", environment="TEST",
                provider="google_ai_studio", model="gemini-3.5-flash-lite", region="",
                auth_type="api_key", credential_ref="ref1", is_active=True,
                api_verification_status="unverified"
            )
            with patch.object(self.app, "get_active_profile", return_value=test_p), \
                 patch("keyring.get_password", return_value="dummy_key"), \
                 patch.object(self.app, "_show_connection_unverified_warning_modal") as mock_modal, \
                 patch.object(self.app, "_proceed_with_recording_start") as mock_proceed:

                # 録音開始ボタン押下
                self.app._on_record_start()
                mock_modal.assert_called_once()
                args = mock_modal.call_args[0]
                self.assertEqual(args[0], "unverified")

                # 利用者が「注意して録音を続ける」を選択した場合 (コールバック呼び出し)
                callback = mock_modal.call_args[1]["callback_on_proceed"]
                callback()
                mock_proceed.assert_called_once()

    def test_09_startup_preserves_prod_recordings(self):
        """起動時に正常保存済みのPROD録音および一時録音が削除されず検知されること (M-03要件)"""
        prod_final = self._create_wav("20261022_120000-20261022_120500_PROD_abcdef12.wav")
        prod_temp = self._create_wav("temp_recording_PROD_abcdef12.wav")

        # 起動時残存音声検知
        remaining = self.app.detect_remaining_prod_audio_on_startup()
        self.assertIn(prod_final, remaining)
        self.assertIn(prod_temp, remaining)

        # 起動時自動パージメソッドを実行しても削除されないこと
        deleted = self.app.purge_prod_audio_on_startup()
        self.assertEqual(deleted, 0, "M-03仕様改定: 録音WAVは削除されないため0件")

        self.assertTrue(os.path.exists(prod_final), "確定PROD録音は安全に保持されること")
        self.assertTrue(os.path.exists(prod_temp), "一時PROD録音は安全に保持されること")

    def test_10_disposable_temp_files_cleaned_on_startup(self):
        """起動時に使い捨て中間ファイル (Opus等) のみが削除されること"""
        from audio_processor import get_app_temp_dir
        app_temp = get_app_temp_dir()
        os.makedirs(app_temp, exist_ok=True)

        temp_opus = os.path.join(app_temp, "temp_opus_deadbeef.ogg")
        with open(temp_opus, "wb") as f:
            f.write(b"dummy")
        temp_conv = os.path.join(app_temp, "conv_audio_feedface.wav")
        with open(temp_conv, "wb") as f:
            f.write(b"dummy")

        cleaned = self.app.cleanup_disposable_temp_files_on_startup()
        self.assertGreaterEqual(cleaned, 2)
        self.assertFalse(os.path.exists(temp_opus))
        self.assertFalse(os.path.exists(temp_conv))

    def test_11_profile_dialog_settings_change_resets_verified(self):
        """プロファイルダイアログでモデルやリージョンを変更した場合に verified が unverified に戻ること"""
        from profile_dialog_ctk import ProfileSettingsDialog
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.profiles = [{
            "id": "p1", "name": "Profile 1", "environment": "TEST",
            "provider": "google_ai_studio", "model": "gemini-3.5-flash-lite",
            "region": "", "auth_type": "api_key", "credential_ref": "ref1",
            "project_id": "", "is_active": True, "api_verification_status": "verified"
        }]
        dialog.profile_listbox = MagicMock()
        dialog.profile_listbox.curselection.return_value = (0,)
        dialog.combo_env = MagicMock()
        dialog.combo_env.get.return_value = "テスト環境"
        dialog.combo_provider = MagicMock()
        dialog.combo_provider.get.return_value = "Google AI Studio"
        dialog.edit_model = MagicMock()
        dialog.edit_model.get.return_value = "gemini-2.5-flash"  # モデル変更
        dialog.edit_name = MagicMock()
        dialog.edit_name.get.return_value = "Profile 1"
        dialog.edit_project = MagicMock()
        dialog.edit_project.get.return_value = ""
        dialog.edit_apikey = MagicMock()
        dialog.edit_apikey.get.return_value = ""
        dialog.pending_api_keys = {}
        dialog._get_current_region_code = MagicMock(return_value="")

        dialog._sync_form_into_current_profile()
        self.assertEqual(
            dialog.profiles[0]["api_verification_status"],
            "unverified",
            "モデル変更により verified が unverified にリセットされること"
        )

    def test_12_local_features_available_during_config_error(self):
        """設定エラー (UNCONFIGURED) 時も一覧表示・再生・削除のローカル機能が利用可能なこと"""
        self.app.current_env = "UNCONFIGURED"
        wav_file = self._create_wav("20261022_100000-20261022_100100_TEST_12345678.wav")

        self.app.refresh_records_list()
        self.assertGreaterEqual(self.app.listbox.size(), 1, "一覧表示が利用可能であること")

        # 項目選択
        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()
        self.assertIsNotNone(self.app.selected_record)

        # 削除実行
        with patch("ctk_messagebox.ask_yes_no", return_value=True), patch("os.remove") as mock_remove:
            self.app._on_delete_selected()
            mock_remove.assert_called_once()


if __name__ == "__main__":
    unittest.main()
