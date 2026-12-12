"""
MeSA Open Beta (B-04 / VER-04): ADC認証切れ・資格情報不在時の検知、再認証案内、状態リセットの検証テスト
"""

import copy
import json
import os
import queue
import shutil
import tempfile
import unittest
import wave
from unittest.mock import MagicMock, patch

os.environ["MESA_TEST_MODE"] = "1"

from google.auth import exceptions as google_auth_exceptions
from google.genai import errors

from ai_client import AIClient, Profile
from audio_processor import AudioProcessor
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from config_manager import ConfigManager
from key_vault_manager import VaultStatus
from main import MeSAPrototypeApp
from profile_dialog_ctk import ProfileSettingsDialog
from safe_wave_writer import SafeWaveWriter


class DummyValidator:
    def validate_in_memory(self, raw_bytes, filename=None, is_external=False):
        return (
            ProvenanceStatus.VERIFIED_PROD,
            {
                "verified_pcm": b"\x00\x00" * 16000,
                "samplerate": 16000,
                "channels": 1,
            },
        )

    def is_transmission_permitted(self, status, current_env="PRODUCTION", is_external=False, user_consented=True):
        return True


class TestB04ADCAuthRecovery(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_b04_test_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir
        self.records_dir = os.path.join(self.temp_dir, "records")
        os.makedirs(self.records_dir, exist_ok=True)
        self.test_wav = os.path.join(self.records_dir, "20261211_090000_PROD_b04.wav")
        with wave.open(self.test_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)
        self.validator = DummyValidator()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        elif "LOCALAPPDATA" in os.environ:
            del os.environ["LOCALAPPDATA"]
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. AudioProcessor: GoogleAuthError / 401 の安全な分類と非漏洩
    # ------------------------------------------------------------------

    def test_01_refresh_error_classified_as_adc_auth_error(self):
        """RefreshError / ReauthFailError 発生時、ADC_AUTH_ERROR として再認証案内が返り、元例外文字列は漏洩しない"""
        mock_client = MagicMock()
        mock_client.profile = Profile(
            id="prod_1", name="PROD", environment="PRODUCTION", provider="vertex_ai",
            model="gemini-3.5-flash", region="asia-northeast1", auth_type="adc",
            credential_ref="", project_id="proj-1",
        )
        mock_client.client.models.generate_content.side_effect = google_auth_exceptions.ReauthFailError(
            "Reauthentication is needed for secret-user@example.com"
        )

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(
            self.test_wav,
            prompt_text="SOAP",
            validator=self.validator,
            user_consented=True,
            current_env="PRODUCTION",
        )

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_code"), "ADC_AUTH_ERROR")
        self.assertEqual(res.get("error_type"), "AuthError")
        self.assertEqual(res.get("finish_reason"), "AUTH_ERROR")
        self.assertIn("ADC認証エラー", res.get("message", ""))
        self.assertIn("ADC認証を開始", res.get("detail", ""))
        self.assertNotIn("secret-user@example.com", res.get("detail", ""))
        self.assertTrue(res.get("source_retained"))
        self.assertTrue(os.path.exists(self.test_wav))

    def test_02_google_auth_transport_and_timeout_not_misclassified_as_adc_expiry(self):
        """トークン更新時の通信断 (TransportError) や TimeoutError はネットワーク/タイムアウトとして扱う"""
        mock_client = MagicMock()
        mock_client.profile = Profile(
            id="prod_1", name="PROD", environment="PRODUCTION", provider="vertex_ai",
            model="gemini-3.5-flash", region="asia-northeast1", auth_type="adc",
            credential_ref="", project_id="proj-1",
        )
        processor = AudioProcessor(mock_client)

        mock_client.client.models.generate_content.side_effect = google_auth_exceptions.TransportError("DNS failed")
        res_net = processor.process_audio(
            self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True, current_env="PRODUCTION"
        )
        self.assertEqual(res_net.get("error_code"), "NETWORK_ERROR")
        self.assertEqual(res_net.get("error_type"), "RequestError")

        mock_client.client.models.generate_content.side_effect = google_auth_exceptions.TimeoutError("Auth timed out")
        res_to = processor.process_audio(
            self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True, current_env="PRODUCTION"
        )
        self.assertEqual(res_to.get("error_code"), "TIMEOUT")
        self.assertEqual(res_to.get("error_type"), "TimeoutException")

    def test_03_vertex_401_api_error_includes_adc_reauth_guidance(self):
        """Vertex AI の HTTP 401 APIError では HTTP_401 分類を維持しつつ ADC 再認証案内を含める"""
        mock_client = MagicMock()
        mock_client.profile = Profile(
            id="prod_1", name="PROD", environment="PRODUCTION", provider="vertex_ai",
            model="gemini-3.5-flash", region="asia-northeast1", auth_type="adc",
            credential_ref="", project_id="proj-1",
        )
        mock_client.client.models.generate_content.side_effect = errors.ClientError(
            401, {"error": {"message": "UNAUTHENTICATED"}}
        )

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(
            self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True, current_env="PRODUCTION"
        )

        self.assertEqual(res.get("error_code"), "HTTP_401")
        self.assertEqual(res.get("status_code"), 401)
        self.assertIn("ADC認証を開始", res.get("detail", ""))

    # ------------------------------------------------------------------
    # 2. AIClient.test_connection: Vertex AI 認証切れ時の返却内容
    # ------------------------------------------------------------------

    def test_04_test_connection_refresh_error_returns_auth_guidance(self):
        """Vertex AI 接続テストで RefreshError が起きた場合、AUTH_ERROR と日本語再認証案内を返す"""
        prod_profile = Profile(
            id="prod_1", name="PROD Tokyo", environment="PRODUCTION", provider="vertex_ai",
            model="gemini-3.5-flash", region="asia-northeast1", auth_type="adc",
            credential_ref="", project_id="proj-1",
        )
        with patch("ai_client._load_authorized_user_credentials", return_value=MagicMock()), \
             patch("ai_client.genai.Client") as mock_genai:
            mock_instance = MagicMock()
            mock_instance.models.generate_content.side_effect = google_auth_exceptions.RefreshError(
                "invalid_grant: Token expired"
            )
            mock_genai.return_value = mock_instance

            client = AIClient(prod_profile)
            res = client.test_connection()

        self.assertFalse(res["success"])
        self.assertEqual(res["message"], "ADC認証エラー（再認証が必要）")
        self.assertEqual(res.get("error_category"), "AUTH_ERROR")
        self.assertIn("ADC認証を開始", res["detail"])
        self.assertNotIn("invalid_grant", res["detail"])

    # ------------------------------------------------------------------
    # 3. MainApp: 送信時 ADC 不在/失効での案内表示・状態リセット・Fail-Closed
    # ------------------------------------------------------------------

    def test_05_send_with_missing_adc_file_guides_user_and_resets_verified_status(self):
        """接続テスト済み PROD プロファイルで送信時に ADC ファイル不在(FileNotFoundError)となった場合、
        ADC_AUTH_ERROR 案内を表示し、ディスク上の確認状態を unverified に戻し、元 WAV を保持する"""
        cfg = ConfigManager()
        cfg.save_profiles([
            {
                "id": "prod_tokyo",
                "name": "PROD Tokyo",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "test-proj",
                "is_active": True,
                "api_verification_status": "verified",
                "last_latency": "0.50秒",
            }
        ])

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.withdraw()
        app.vault_status = VaultStatus.HEALTHY
        app.active_key = b"\x01" * 32
        app.active_key_id = b"\x02" * 8
        app.active_key_info = {"hmac_key": app.active_key, "key_id": app.active_key_id}
        app.validator = AudioProvenanceValidator(app.active_key, app.active_key_id)
        app.current_env = "PRODUCTION"

        signed_wav = os.path.join(self.records_dir, "20261211_090001_PROD_signed.wav")
        writer = SafeWaveWriter(signed_wav)
        writer.write_frames(b"\x00\x00" * 1600)
        writer.close(env="PRODUCTION", key_info=app.active_key_info)

        active_prof = Profile(**cfg.load_profiles()[0])

        with patch.object(app, "_get_active_profile_for_env", return_value=active_prof), \
             patch("main.AIClient", side_effect=FileNotFoundError("Google ADC ファイルが見つかりません")), \
             patch("ctk_messagebox.show_error") as mock_err, \
             patch.object(app.logger, "error") as mock_log_err:

            app._start_transmission_thread(signed_wav, send_mode="normal", is_external=False)
            app.active_send_worker.join(timeout=3.0)
            app._poll_transmission_queue()

            mock_err.assert_called_once()
            _, err_body = mock_err.call_args[0]
            self.assertIn("ADC認証エラー", err_body)
            self.assertIn("ADC認証を開始", err_body)
            self.assertIn("元の録音ファイルが残っていることを確認しました", err_body)
            self.assertTrue(os.path.exists(signed_wav))

            err_logs = [c[0][0] for c in mock_log_err.call_args_list]
            self.assertTrue(any("分類=ADC_AUTH_ERROR" in m and "例外種別=AuthError" in m for m in err_logs))

        reloaded = cfg.load_profiles()
        self.assertEqual(reloaded[0]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", reloaded[0])

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_06_reset_active_adc_respects_fail_closed_on_corrupt_profiles(self):
        """profiles.dat が破損状態 (is_profiles_save_permitted=False) の場合、送信時リセットも書き込みを行わない"""
        cfg = ConfigManager()
        with open(cfg.profiles_path, "wb") as f:
            f.write(b"CORRUPTED_BYTES")
        cfg._profiles_status = None
        cfg.load_profiles_with_status()
        self.assertFalse(cfg.is_profiles_save_permitted())

        app = MagicMock(spec=MeSAPrototypeApp)
        app.config_manager = cfg
        app.logger = MagicMock()
        app._update_profile_verification_fields_on_disk = (
            MeSAPrototypeApp._update_profile_verification_fields_on_disk.__get__(app, MeSAPrototypeApp)
        )

        res = MeSAPrototypeApp._reset_active_adc_verification_on_auth_error(app, "prod_tokyo")
        self.assertFalse(res)
        with open(cfg.profiles_path, "rb") as f:
            self.assertEqual(f.read(), b"CORRUPTED_BYTES")

    # ------------------------------------------------------------------
    # 4. ProfileSettingsDialog: TEST + Vertex AI の revoke リセット整合
    # ------------------------------------------------------------------

    def test_07_revoke_resets_both_prod_and_test_vertex_profiles_leaving_ai_studio_untouched(self):
        """ADC 認証解除時、PRODUCTION と TEST+Vertex AI の両方が unverified になり、
        TEST+AI Studio (api_key) は元の verified を維持する"""
        cfg = ConfigManager()
        profiles = [
            {
                "id": "prod_1",
                "name": "PROD Tokyo",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "proj-prod",
                "is_active": True,
                "api_verification_status": "verified",
                "last_latency": "0.25秒",
            },
            {
                "id": "test_vertex",
                "name": "TEST Vertex",
                "environment": "TEST",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "proj-test",
                "is_active": False,
                "api_verification_status": "verified",
                "last_latency": "0.31秒",
            },
            {
                "id": "test_aistudio",
                "name": "TEST AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.6-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_1",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "verified",
                "last_latency": "0.18秒",
            },
        ]
        cfg.save_profiles(profiles)

        from app_logger import setup_logger
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = False
        dialog._is_adc_running = False
        dialog.config_manager = cfg
        dialog.profiles = copy.deepcopy(profiles)
        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)
        dialog.current_profile_index = 1
        dialog._get_selected_index = MagicMock(return_value=1)
        dialog.btn_launch_adc = MagicMock()
        dialog.btn_revoke_adc = MagicMock()
        dialog.btn_conn_test = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._update_status_display_for_current = MagicMock()
        dialog._show_adc_info_dialog = MagicMock()
        dialog._show_adc_warning_dialog = MagicMock()

        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="test_vertex")

        self.assertEqual(dialog.profiles[0]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[0])
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[1])
        self.assertEqual(dialog.profiles[2]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[2]["last_latency"], "0.18秒")

        saved = cfg.load_profiles()
        by_id = {p["id"]: p for p in saved}
        self.assertEqual(by_id["prod_1"]["api_verification_status"], "unverified")
        self.assertEqual(by_id["test_vertex"]["api_verification_status"], "unverified")
        self.assertEqual(by_id["test_aistudio"]["api_verification_status"], "verified")

    def test_08_profile_test_connection_401_appends_adc_guidance_and_logs_auth_error_category(self):
        """接続設定テストで Vertex AI 401 または AUTH_ERROR が出た場合の誘導文・ログ分類を確認"""
        from app_logger import setup_logger
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = True
        dialog._active_test_id = "tid_1"
        dialog.btn_conn_test = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._show_connection_result_dialog = MagicMock()
        dialog.profiles = [
            {
                "id": "test_vertex",
                "name": "TEST Vertex",
                "environment": "TEST",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "api_verification_status": "verified",
            }
        ]

        res_401 = {
            "success": False,
            "message": "API Error",
            "detail": "Request had invalid authentication credentials.",
            "error_type": "ClientError",
            "status_code": 401,
            "elapsed": 0.4,
        }
        dialog._on_test_finished(res_401, dialog.profiles[0], 0)
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "failed")
        title, msg = dialog._show_connection_result_dialog.call_args[0][:2]
        self.assertEqual(title, "接続テスト失敗")
        self.assertIn("ADC認証を開始", msg)

        with patch.object(dialog.logger, "warning") as mock_warn:
            dialog._log_diagnostic_event(
                "CONN_TEST_FAIL",
                dialog.profiles[0],
                result={
                    "success": False,
                    "message": "ADC認証エラー（再認証が必要）",
                    "error_type": "RefreshError",
                    "error_category": "AUTH_ERROR",
                    "elapsed": 0.3,
                },
            )
            log_line = mock_warn.call_args[0][0]
            self.assertIn("error_category=AUTH_ERROR", log_line)


if __name__ == "__main__":
    unittest.main()
