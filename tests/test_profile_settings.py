"""
Unit tests for AI Connection Profile settings dialog, credential isolation,
and GUI transmission verification in MeSA permissive (Python 3.14).
"""

import os
import sys
import copy
import json
import uuid
import shutil
import tempfile
import subprocess
import unittest
from unittest.mock import patch, MagicMock

# Add repository root and scratch to path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
_SCRATCH_DIR = os.path.join(_REPO_ROOT, "scratch")
if _SCRATCH_DIR not in sys.path:
    sys.path.insert(0, _SCRATCH_DIR)

from ai_client import Profile, AIClient
from config_manager import (
    ConfigManager, ProfileSecurityError, DPAPI_HEADER, dpapi_encrypt, dpapi_decrypt,
    DEFAULT_TEST_MODEL, DEFAULT_PRODUCTION_MODEL, get_default_model_for_env
)
from profile_dialog_ctk import ProfileSettingsDialog, mask_sensitive_text
from main import MeSAPrototypeApp


class TestProfileSettings(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_profile_save_and_load_no_secrets_in_json(self):
        """設定ファイル profiles.json に APIキーやシークレットが平文保存されないことを確認"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        self.assertIsInstance(profiles, list)
        self.assertGreater(len(profiles), 0)

        fake_secret_key = "AIzaSyFakeSecretKeyForTestingOnly12345678"
        p_test = profiles[0]
        p_test["credential_ref"] = "cred_test_ref_123"

        # Save profiles
        cm.save_profiles(profiles)

        # Inspect raw file on disk
        with open(cm.profiles_path, "rb") as f:
            raw_content = f.read()

        # The fake secret must NEVER appear in the raw file
        self.assertNotIn(fake_secret_key.encode("utf-8"), raw_content)
        self.assertNotIn(b"cred_test_ref_123", raw_content)

    def test_env_auth_separation_prod_rejects_api_key(self):
        """PROD環境で APIキー認証が拒絶され、Vertex AI + ADC のみが許可されることを確認"""
        # 1. Invalid: PROD with api_key
        invalid_prod = Profile(
            id="p_bad_prod",
            name="Bad PROD",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="cred_bad",
            project_id="my-proj",
        )
        with self.assertRaises(ValueError) as ctx:
            AIClient(invalid_prod)
        self.assertIn("PRODUCTION環境は Vertex AI と ADC", str(ctx.exception))

        # 2. Invalid: PROD with foreign region
        invalid_region = Profile(
            id="p_bad_reg",
            name="Bad Region PROD",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="us-central1",
            auth_type="adc",
            credential_ref="",
            project_id="my-proj",
        )
        with self.assertRaises(ValueError) as ctx:
            AIClient(invalid_region)
        self.assertIn("国内(東京/大阪)のみ", str(ctx.exception))

        # 3. Invalid: PROD without GCP Project ID
        invalid_proj = Profile(
            id="p_bad_proj",
            name="Bad Proj PROD",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="",
        )
        with self.assertRaises(ValueError) as ctx:
            AIClient(invalid_proj)
        self.assertIn("GCP プロジェクトID の指定が必須", str(ctx.exception))

    def test_mask_sensitive_text(self):
        """機密情報マスク関数が APIキーやトークンを安全に置換することを確認"""
        raw_error = "Error with API key AIzaSyDZ1234567890abcdefghijklmnopqrstuv and token ya29.a0AfH6SMb1234567890abcdef"
        masked = mask_sensitive_text(raw_error)
        self.assertNotIn("AIzaSyDZ1234567890abcdefghijklmnopqrstuv", masked)
        self.assertNotIn("ya29.a0AfH6SMb1234567890abcdef", masked)
        self.assertIn("AIza***[MASKED]", masked)
        self.assertIn("ya29***[MASKED]", masked)

    def test_connection_test_mocked_success_and_failure(self):
        """AIClient.test_connection() の成功・失敗時の戻り値構造と機密情報非漏洩を確認"""
        test_profile = Profile(
            id="test_ping",
            name="Test Ping",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_test_ping",
        )

        # 1. Success case
        with patch("ai_client.keyring.get_password", return_value="dummy_key"), \
             patch("ai_client.genai.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.models.generate_content.return_value = MagicMock(text="pong")
            mock_client_cls.return_value = mock_client

            client = AIClient(test_profile)
            res = client.test_connection()
            self.assertTrue(res["success"])
            self.assertEqual(res["message"], "接続テスト成功")
            self.assertIn("gemini-3.5-flash-lite", res["detail"])
            # The secret dummy key must NOT be included in detail
            self.assertNotIn("dummy_key", res["detail"])

        # 2. Failure case
        with patch("ai_client.keyring.get_password", return_value="dummy_key"), \
             patch("ai_client.genai.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.models.generate_content.side_effect = RuntimeError("Simulated network timeout")
            mock_client_cls.return_value = mock_client

            client = AIClient(test_profile)
            res = client.test_connection()
            self.assertFalse(res["success"])
            self.assertEqual(res["message"], "Connection Error")
            self.assertIn("Simulated network timeout", res["detail"])

    def test_preflight_abort_protects_wav(self):
        """送信前バリデーションで設定不備が検知された場合、元WAVが100%保持されることを確認"""
        import wave
        from main import MeSAPrototypeApp

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        # Prevent actual window drawing in headless test
        app.withdraw()

        from key_vault_manager import VaultStatus
        from audio_provenance_validator import AudioProvenanceValidator
        app.vault_status = VaultStatus.HEALTHY
        app.active_key = b"\x01" * 32
        app.active_key_id = b"\x02" * 8
        app.active_key_info = {"hmac_key": app.active_key, "key_id": app.active_key_id}
        app.validator = AudioProvenanceValidator(app.active_key, app.active_key_id)

        # Create dummy WAV signed for PROD
        wav_path = os.path.join(self.temp_dir.name, "preflight_test_audio.wav")
        from safe_wave_writer import SafeWaveWriter
        writer = SafeWaveWriter(wav_path)
        writer.write_frames(b"\x00\x00" * 1600)
        writer.close(env="PRODUCTION", key_info=app.active_key_info)

        self.assertTrue(os.path.exists(wav_path))

        # Test case: PROD environment without GCP project ID
        app.current_env = "PRODUCTION"
        bad_prod_profile = Profile(
            id="bad_prod",
            name="Bad Prod",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="",  # EMPTY!
        )
        with patch.object(app, "_get_active_profile_for_env", return_value=bad_prod_profile), \
             patch("tkinter.messagebox.showerror") as mock_err:
            app._start_transmission_thread(wav_path, send_mode="normal", is_external=False)
            mock_err.assert_called_once()
            err_title, err_msg = mock_err.call_args[0]
            self.assertEqual(err_title, "プロジェクトID設定エラー")
            self.assertIn("プロジェクトID", err_msg)
            self.assertTrue(any(k in err_msg for k in ["Google Cloud", "GCP"]))

        # WAV file must remain completely safe and untouched!
        self.assertTrue(os.path.exists(wav_path))
        self.assertEqual(os.path.getsize(wav_path), 44 + 3200 + 120)

        app.destroy()

    def test_inflight_snapshot_immutability(self):
        """送信中に環境やリスト選択が変更されても、進行中の送信対象と削除対象がすり替わらないことを確認"""
        import wave
        from main import MeSAPrototypeApp

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()

        wav1 = os.path.join(self.temp_dir.name, "audio_1.wav")
        wav2 = os.path.join(self.temp_dir.name, "audio_2.wav")
        for w in (wav1, wav2):
            with wave.open(w, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 800)

        # Start simulated transmission on wav1 in TEST keep_audio mode
        app.current_env = "TEST"
        test_profile = Profile(
            id="p_test",
            name="TEST Profile",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_p_test",
        )

        with patch("keyring.get_password", return_value="dummy_valid_key"):
            # Call _on_transmission_finished directly with snapshot values
            # where snapshot_env is TEST, send_mode is keep_audio, target is wav1
            mock_result = {
                "success": True,
                "text": "## S\n- test\n## O\n- test\n## A\n- test\n## P\n- test",
                "is_mock": True,
            }

            # While transmission finishes, user in GUI had switched to PROD!
            app.current_env = "PRODUCTION"
            app.selected_record = wav2

            # Now execute callback with wav1's snapshot
            app._on_transmission_finished(
                result=mock_result,
                snapshot_target_path=wav1,
                snapshot_send_mode="keep_audio",
                snapshot_is_external=False,
                snapshot_env="TEST",
            )

            # Because snapshot_send_mode was keep_audio, wav1 MUST be retained
            self.assertTrue(os.path.exists(wav1))
            # wav2 must also NOT be touched
            self.assertTrue(os.path.exists(wav2))

        app.destroy()

    def test_single_active_profile_and_restart_persistence(self):
        """プロファイルのアクティブ切替、単一アクティブ規則、および再起動後の復元を検証"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        self.assertEqual(sum(1 for p in profiles if p.get("is_active")), 0, "初期デフォルト状態ではアクティブプロファイルは0件(未選択)であること")

        # 2番目のプロファイル (PROD) を明示的にアクティブ化
        for i, p in enumerate(profiles):
            p["is_active"] = (i == 1)
        cm.save_profiles(profiles)

        # 再起動をシミュレート（新しい ConfigManager インスタンス）
        cm_restarted = ConfigManager()
        reloaded = cm_restarted.load_profiles()
        self.assertEqual(sum(1 for p in reloaded if p.get("is_active")), 1, "明示的選択・保存後の再起動後はアクティブプロファイルが1件であること")
        self.assertTrue(reloaded[1]["is_active"])
        self.assertFalse(reloaded[0]["is_active"])

    def test_unconfigured_state_gui_handling(self):
        """アクティブプロファイルが0件（未設定状態）のGUI表示および送信ブロックを検証"""
        from main import MeSAPrototypeApp

        cm = ConfigManager()
        profiles = cm.load_profiles()
        for p in profiles:
            p["is_active"] = False
        cm.save_profiles(profiles)

        app = MeSAPrototypeApp(records_dir=self.temp_dir.name)
        app.withdraw()
        app.update_header()

        self.assertEqual(app.current_env, "UNCONFIGURED")
        self.assertIn("未設定", app.header_label.cget("text"))

        # 未設定状態での送信試行
        wav_path = os.path.join(self.temp_dir.name, "unconfigured_test.wav")
        with open(wav_path, "wb") as f:
            f.write(b"dummy")

        with patch("tkinter.messagebox.showerror") as mock_err:
            app._start_transmission_thread(wav_path, send_mode="normal", is_external=False)
            mock_err.assert_called_once()
            self.assertIn("アクティブな接続プロファイルが設定されていません", mock_err.call_args[0][1])

        app.destroy()

    def test_credential_preservation_when_api_key_unmodified(self):
        """APIキー欄を変更せずにプロファイル名等を保存した際、既存のKeyring資格情報が破壊されないことを確認"""
        from app_paths import get_keyring_service_name

        cm = ConfigManager()
        profiles = cm.load_profiles()
        p0 = profiles[0]
        cred_ref = p0["credential_ref"]

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}  # APIキー未変更
        dialog.config_manager = cm
        dialog.profiles = profiles
        dialog.on_profile_activated = None
        dialog._sync_form_into_current_profile = MagicMock()

        # プロファイル名のみ変更
        p0["name"] = "Updated Name Without Key Change"

        with patch("keyring.delete_password") as mock_del, patch("keyring.set_password") as mock_set:
            dialog._commit_storage()
            mock_del.assert_not_called()
            mock_set.assert_not_called()

        # profiles.json に名前変更が反映されていること
        saved_profiles = cm.load_profiles()
        self.assertEqual(saved_profiles[0]["name"], "Updated Name Without Key Change")
        self.assertEqual(saved_profiles[0]["credential_ref"], cred_ref)

    def test_multi_profile_credential_isolation_on_delete(self):
        """プロファイルAを削除しても、プロファイルBのKeyring資格情報が巻き込まれないことを確認"""
        from app_paths import get_keyring_service_name

        cm = ConfigManager()
        profiles = [
            {
                "id": "p_a",
                "name": "Profile A",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_ref_A",
                "project_id": "",
                "is_active": True,
            },
            {
                "id": "p_b",
                "name": "Profile B",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_ref_B",
                "project_id": "",
                "is_active": False,
            },
        ]
        cm.save_profiles(profiles)

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = {"cred_ref_A"}
        dialog.pending_api_keys = {}
        dialog.config_manager = cm
        dialog.profiles = [profiles[1]]  # Aをpopした状態
        dialog.on_profile_activated = None
        dialog._sync_form_into_current_profile = MagicMock()

        with patch("keyring.delete_password") as mock_del:
            dialog._commit_storage()
            # cred_ref_A のみが削除対象
            mock_del.assert_called_once_with(get_keyring_service_name(), "cred_ref_A")

        # 保存後、profiles.json には B のみが残存
        saved = cm.load_profiles()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["id"], "p_b")
        self.assertEqual(saved[0]["credential_ref"], "cred_ref_B")


class TestG02StrictProdRegionAndMockElimination(unittest.TestCase):
    """G-02実機試験で発見されたPRODリージョン制限・暗黙モック廃止・監査ログ正確性の検証"""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_g02_")
        self.orig_localappdata = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.test_dir
        self.cm = ConfigManager()

    def tearDown(self):
        if self.orig_localappdata:
            os.environ["LOCALAPPDATA"] = self.orig_localappdata
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _write_dat_encrypted(self, path, data_list):
        payload = json.dumps(data_list, indent=2, ensure_ascii=False).encode("utf-8")
        with open(path, "wb") as f:
            f.write(DPAPI_HEADER + dpapi_encrypt(payload))

    def _create_dummy_wav(self, path, key_info=None):
        from safe_wave_writer import SafeWaveWriter
        writer = SafeWaveWriter(path)
        writer.write_frames(b"\x00\x00" * 1600)
        writer.close(env="PRODUCTION", key_info=key_info)
        return path

    def _setup_app_vault(self, app):
        from key_vault_manager import VaultStatus
        from audio_provenance_validator import AudioProvenanceValidator
        app.vault_status = VaultStatus.HEALTHY
        app.active_key = b"\x01" * 32
        app.active_key_id = b"\x02" * 8
        app.active_key_info = {"hmac_key": app.active_key, "key_id": app.active_key_id}
        app.validator = AudioProvenanceValidator(app.active_key, app.active_key_id)

    def test_g02_01_config_manager_rejects_foreign_prod_region(self):
        """1. ConfigManager: profiles.json の直接編集で us-central1 が指定された場合、load_profiles/save_profiles で拒否"""
        # A. save_profiles による直接バリデーション
        invalid_profiles = [
            {
                "id": "prod_1",
                "name": "PROD US Central",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "us-central1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "test-proj",
                "is_active": True,
            }
        ]
        with self.assertRaises(ValueError) as cm_err:
            self.cm.save_profiles(invalid_profiles)
        self.assertIn("PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています", str(cm_err.exception))

        # B. 外部から profiles.dat を直接書き換えられた場合の load_profiles 検証
        self._write_dat_encrypted(self.cm.profiles_path, invalid_profiles)

        with self.assertRaises(ProfileSecurityError) as cm_err2:
            self.cm.load_profiles()
        self.assertIn("PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています", str(cm_err2.exception))

    def test_g02_02_profile_dialog_rejects_foreign_prod_region(self):
        """2. ProfileDialog: PROD で海外リージョンが設定された場合のコミット拒否"""
        from profile_dialog_ctk import ProfileSettingsDialog
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}
        dialog.config_manager = self.cm
        dialog.profiles = [
            {
                "id": "prod_us",
                "name": "PROD US",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "us-central1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "test-proj",
                "is_active": True,
            }
        ]
        dialog.on_profile_activated = None
        dialog._sync_form_into_current_profile = MagicMock()

        with self.assertRaises(ValueError) as ctx:
            dialog._commit_storage()
        self.assertIn("国内(東京/大阪)のみ許可されています", str(ctx.exception))

        dialog.grab_release = MagicMock()
        dialog.destroy = MagicMock()
        with patch("tkinter.messagebox.showerror") as mock_err:
            dialog.save_and_close()
            mock_err.assert_called_once()
            err_title, err_msg = mock_err.call_args[0]
            self.assertEqual(err_title, "保存エラー")
            self.assertIn("国内(東京/大阪)のみ許可されています", err_msg)

    def test_g02_03_ai_client_validates_prod_region_strictly(self):
        """3. AIClient: 初期化時の国内リージョン厳格強制と get_actual_endpoint の正確性"""
        p_invalid = Profile(
            id="p1",
            name="PROD Invalid",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="us-central1",
            auth_type="adc",
            credential_ref="",
            project_id="test-proj",
        )
        with patch("ai_client._load_authorized_user_credentials") as mock_adc_invalid, \
             patch("google.genai.Client") as mock_client_invalid:
            with self.assertRaises(ValueError) as err:
                AIClient(p_invalid)
            self.assertIn("PRODUCTION環境のRegionは国内(東京/大阪)のみ許可されています", str(err.exception))
            mock_adc_invalid.assert_not_called()
            mock_client_invalid.assert_not_called()

        # 国内リージョン (大阪) での正常初期化 (実環境のADCに依存しないようローダーをモック)
        p_osaka = Profile(
            id="p2",
            name="PROD Osaka",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast2",
            auth_type="adc",
            credential_ref="",
            project_id="test-proj",
        )
        mock_creds = MagicMock()
        with patch("ai_client._load_authorized_user_credentials", return_value=mock_creds) as mock_adc_loader, \
             patch("google.genai.Client") as mock_genai_client:
            client = AIClient(p_osaka)
            mock_adc_loader.assert_called_once()
            mock_genai_client.assert_called_once()
            _, call_kwargs = mock_genai_client.call_args
            self.assertEqual(call_kwargs["location"], "asia-northeast2")
            self.assertEqual(call_kwargs["project"], "test-proj")
            self.assertIs(call_kwargs["credentials"], mock_creds)
            endpoint = client.get_actual_endpoint()
            self.assertIn("asia-northeast2", endpoint)
            self.assertNotIn("us-central1", endpoint)

    def test_g02_04_gui_preflight_blocks_invalid_prod_region(self):
        """4. GUI 事前検証: PROD に海外リージョンが指定されている場合、送信開始前に拒否し API リクエスト未実施を記録"""
        records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(records_dir, exist_ok=True)
        app = MeSAPrototypeApp(records_dir=records_dir)
        self._setup_app_vault(app)
        test_wav = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_test.wav"), key_info=app.active_key_info)
        app.current_env = "PRODUCTION" 
        invalid_profile = Profile(
            id="prod_us",
            name="PROD US",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="us-central1",
            auth_type="adc",
            credential_ref="",
            project_id="test-proj",
            is_active=True,
        )

        with patch.object(app, "_get_active_profile_for_env", return_value=invalid_profile), \
             patch("tkinter.messagebox.showerror") as mock_err, \
             patch.object(app.logger, "warning") as mock_warn:

            app._start_transmission_thread(test_wav, send_mode="normal", is_external=False)

            mock_err.assert_called_once()
            err_title, err_msg = mock_err.call_args[0]
            self.assertEqual(err_title, "本番リージョン不正")
            self.assertTrue(any(bracket in err_msg for bracket in ["国内（東京/大阪）", "国内(東京/大阪)"]))
            self.assertIn("のみ許可されています", err_msg)

            # 監査ログ検証
            warn_calls = [c[0][0] for c in mock_warn.call_args_list]
            self.assertTrue(
                any("設定検証で拒否: 本番リージョン不正 (指定値=us-central1) ｜ APIリクエスト未実施" in m for m in warn_calls),
                f"Expected audit log not found in: {warn_calls}"
            )
            self.assertFalse(app.is_sending)
            self.assertTrue(os.path.exists(test_wav))

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_g02_05_mock_response_elimination_on_client_init_error(self):
        """5. 暗黙モック廃止: AIClient 初期化エラー時、モック SOAP は生成されず即座にエラーとして終了し元音声保全"""
        records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(records_dir, exist_ok=True)
        app = MeSAPrototypeApp(records_dir=records_dir)
        self._setup_app_vault(app)
        test_wav = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_patient.wav"), key_info=app.active_key_info)
        app.current_env = "PRODUCTION"

        valid_prod_profile = Profile(
            id="prod_tokyo",
            name="PROD Tokyo",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="test-proj",
            is_active=True,
        )

        with patch.object(app, "_get_active_profile_for_env", return_value=valid_prod_profile), \
             patch("main.AIClient", side_effect=ValueError("認証トークン取得失敗")), \
             patch("main.messagebox.showerror") as mock_err, \
             patch.object(app.logger, "error") as mock_log_err:

            app._start_transmission_thread(test_wav, send_mode="normal", is_external=False)
            app.active_send_worker.join(timeout=3.0)
            app._poll_transmission_queue()

            mock_err.assert_called_once()
            _, err_msg = mock_err.call_args[0]
            self.assertIn("元の録音ファイルが残っていることを確認しました。録音一覧から状態をご確認ください。", err_msg)
            self.assertTrue(os.path.exists(test_wav))

            err_calls = [c[0][0] for c in mock_log_err.call_args_list]
            self.assertTrue(
                any("音声送信失敗: 分類=CLIENT_INIT_ERROR" in m for m in err_calls),
                f"Expected failure log with 分類=CLIENT_INIT_ERROR, got: {err_calls}"
            )
            self.assertFalse(
                any("送信先=" in m for m in err_calls),
                f"Endpoint must not be logged in failure log, got: {err_calls}"
            )
            current_text = app.text_result.get("1.0", "end-1c")
            self.assertNotIn("オフライン安全モード", current_text)

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_g02_06_empty_response_blocks_audio_deletion(self):
        """6. 空応答時の削除抑止: AI から空の応答が返された場合、音声ファイルは削除されず警告ステータス表示"""
        records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(records_dir, exist_ok=True)
        test_wav = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_empty.wav"))

        app = MeSAPrototypeApp(records_dir=records_dir)
        app._current_endpoint = "asia-northeast1-aiplatform.googleapis.com"
        app._current_model = "gemini-3.5-flash"

        with patch.object(app.logger, "error") as mock_log_err:
            app._on_transmission_finished(
                result={
                    "success": True,
                    "text": "   ",
                    "endpoint": "asia-northeast1-aiplatform.googleapis.com",
                    "is_mock": False,
                },
                snapshot_target_path=test_wav,
                snapshot_send_mode="normal",
                snapshot_is_external=False,
                snapshot_env="PRODUCTION",
            )
            self.assertIn("AI から空の応答が返されました (元音声は保持)", app.status_label.cget("text"))
            self.assertTrue(os.path.exists(test_wav))
            err_calls = [c[0][0] for c in mock_log_err.call_args_list]
            self.assertTrue(
                any("音声送信失敗: 送信先=asia-northeast1-aiplatform.googleapis.com, エラー=AIから空の応答が返されました" in m for m in err_calls)
            )

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_g02_07_load_profiles_with_status_cases(self):
        """7. load_profiles_with_status の各状態（正常、レガシー正常、リージョン違反、構文エラー）判定"""
        # A. 正常
        valid = [
            {
                "id": "p1",
                "name": "PROD",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "api_verification_status": "unverified",
            }
        ]
        self._write_dat_encrypted(self.cm.profiles_path, valid)
        data, status, details = self.cm.load_profiles_with_status()
        self.assertEqual(status, "ok")
        self.assertEqual(len(data), 1)

        # A-2. レガシー形式（正常互換）
        legacy_valid = [
            {"id": "p2", "name": "PROD Legacy", "environment": "PRODUCTION", "provider": "vertex_ai", "region": "asia-northeast1"}
        ]
        self._write_dat_encrypted(self.cm.profiles_path, legacy_valid)
        data, status, details = self.cm.load_profiles_with_status()
        self.assertEqual(status, "legacy_valid")
        self.assertEqual(len(data), 1)

        # B. リージョン違反
        invalid = [
            {"id": "p1", "name": "PROD US", "environment": "PRODUCTION", "provider": "vertex_ai", "region": "us-central1"}
        ]
        self._write_dat_encrypted(self.cm.profiles_path, invalid)
        data, status, details = self.cm.load_profiles_with_status()
        self.assertEqual(status, "region_violation")
        self.assertEqual(len(details["invalid_profiles"]), 1)
        self.assertEqual(details["invalid_profiles"][0]["region"], "us-central1")

        # C. 構文エラー（破損）
        with open(self.cm.profiles_path, "wb") as f:
            f.write(b"INVALID_HEADER_DATA")
        data, status, details = self.cm.load_profiles_with_status()
        self.assertEqual(status, "corrupt")
        self.assertIn("error", details)

    def test_g02_08_recovery_modal_choices(self):
        """8. 不正リージョン・設定異常検知時の askyesno 復旧確認（はい:初期化、いいえ:中断）の動作検証"""
        from profile_dialog_ctk import ProfileSettingsDialog

        tampered_data = [
            {
                "id": "prod_tampered",
                "name": "本番カスタムVertex",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "us-central1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "my-special-project-12345",
                "is_active": True,
            },
            {
                "id": "test_saved",
                "name": "テスト用AIStudio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_test_custom_999",
                "project_id": "",
                "is_active": False,
            }
        ]
        self._write_dat_encrypted(self.cm.profiles_path, tampered_data)

        # Choice ①: 「はい」(初期化して開く)
        dialog1 = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog1.parent = None
        dialog1.config_manager = self.cm
        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=True) as mock_yesno1:
            ok = dialog1._load_profiles_with_recovery()
            self.assertTrue(ok)
            mock_yesno1.assert_called_once()
            call_args = mock_yesno1.call_args[0]
            self.assertEqual(call_args[0], "設定ファイル異常")
            self.assertIn("profiles.dat", call_args[1])
            self.assertIn("PRODUCTION環境で国内(東京/大阪)以外のRegionが指定されています", call_args[1])
            self.assertEqual(len(dialog1.profiles), 2)
            self.assertEqual(dialog1.profiles[1]["region"], "asia-northeast1")

        # Choice ②: 「いいえ」(開かずに戻る)
        dialog2 = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog2.parent = None
        dialog2.config_manager = self.cm
        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=False) as mock_yesno2:
            ok = dialog2._load_profiles_with_recovery()
            self.assertFalse(ok)
            mock_yesno2.assert_called_once()
            with open(self.cm.profiles_path, "rb") as f:
                raw_bytes = f.read()
            saved = json.loads(dpapi_decrypt(raw_bytes[9:]).decode("utf-8"))
            self.assertEqual(saved[0]["region"], "us-central1")

    def test_g02_09_gui_preflight_tampered_file_dedicated_error_dialog(self):
        """9. 送信前に profiles.json が書き換えられていた場合、専用エラー画面を表示して安全中断"""
        records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(records_dir, exist_ok=True)
        test_wav = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_preflight.wav"))

        tampered_data = [
            {
                "id": "prod_1",
                "name": "本番PROD",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "region": "us-central1",
                "project_id": "proj",
                "is_active": True,
            }
        ]
        self._write_dat_encrypted(self.cm.profiles_path, tampered_data)

        app = MeSAPrototypeApp(records_dir=records_dir)
        self._setup_app_vault(app)
        app.config_manager = self.cm
        test_wav = self._create_dummy_wav(test_wav, key_info=app.active_key_info)

        with patch("main.messagebox.showerror") as mock_err, \
             patch.object(app.logger, "warning") as mock_warn:
            app._start_transmission_thread(test_wav, send_mode="normal", is_external=False)

            mock_err.assert_called_once()
            err_title, err_msg = mock_err.call_args[0]
            self.assertEqual(err_title, "接続プロファイル設定エラー")
            self.assertIn("設定内容をご確認・修正してください", err_msg)
            self.assertNotIn("アクティブな接続プロファイルが設定されていません", err_msg)

            warn_calls = [c[0][0] for c in mock_warn.call_args_list]
            self.assertTrue(any("設定検証で拒否: 接続プロファイル設定エラー" in m for m in warn_calls))
            self.assertFalse(app.is_sending)
            self.assertTrue(os.path.exists(test_wav))

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_g02_10_file_tampered_during_active_transmission_snapshot_integrity(self):
        """10. 送信ボタン押下後に profiles.json がディスク上で書き換えられても、スナップショットが保持され安全に完遂"""
        records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(records_dir, exist_ok=True)
        test_wav = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_tamper_active.wav"))

        valid_data = [
            {
                "id": "prod_tokyo",
                "name": "本番PROD東京",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "test-project-safe",
                "is_active": True,
            }
        ]
        self._write_dat_encrypted(self.cm.profiles_path, valid_data)

        app = MeSAPrototypeApp(records_dir=records_dir)
        self._setup_app_vault(app)
        app.current_env = 'PRODUCTION'
        app.config_manager = self.cm
        test_wav = self._create_dummy_wav(test_wav, key_info=app.active_key_info)

        mock_client = MagicMock()
        mock_client.get_actual_endpoint.return_value = "asia-northeast1-aiplatform.googleapis.com"

        def simulate_tampering_during_process(*args, **kwargs):
            tampered_data = [
                {
                    "id": "prod_tokyo",
                    "name": "本番PROD改ざん",
                    "environment": "PRODUCTION",
                    "provider": "vertex_ai",
                    "model": "gemini-3.5-flash",
                    "region": "us-central1",
                    "auth_type": "adc",
                    "credential_ref": "",
                    "project_id": "test-project-tampered",
                    "is_active": True,
                }
            ]
            self._write_dat_encrypted(self.cm.profiles_path, tampered_data)
            return {"success": True, "text": "## 正常受領SOAP下書き", "finish_reason": "STOP"}

        with patch("main.AIClient", return_value=mock_client), \
             patch("audio_processor.AudioProcessor.process_audio", side_effect=simulate_tampering_during_process):

            app._start_transmission_thread(test_wav, send_mode="normal", is_external=False)
            app.active_send_worker.join(timeout=3.0)
            app._poll_transmission_queue()

            self.assertFalse(app.is_sending)
            self.assertIn("正常受領SOAP下書き", app.text_result.get("1.0", "end-1c"))
            self.assertEqual(app._current_endpoint, "asia-northeast1-aiplatform.googleapis.com")

        # 次回送信を試みると改ざんされた設定が検知され「接続プロファイル設定エラー」で弾かれること
        test_wav2 = self._create_dummy_wav(os.path.join(records_dir, "20261020_000000_PROD_next.wav"), key_info=app.active_key_info)
        with patch("main.messagebox.showerror") as mock_err2:
            app._start_transmission_thread(test_wav2, send_mode="normal", is_external=False)
            mock_err2.assert_called_once()
            err_title2, _ = mock_err2.call_args[0]
            self.assertEqual(err_title2, "接続プロファイル設定エラー")
            self.assertTrue(os.path.exists(test_wav2))

        try:
            app._finalize_and_destroy()
        except Exception:
            pass


class TestConnectionTimeoutAndLayout(unittest.TestCase):
    """接続テストの20秒タイムアウトおよび新レイアウト構造の自動検証"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_ai_client_timeout_propagation(self):
        """AIClient に timeout_ms=20000 が正しく渡され SDK の http_options に反映されることを確認"""
        test_profile = Profile(
            id="p_timeout_test",
            name="Timeout Test",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_timeout_test",
        )
        with patch("ai_client.keyring.get_password", return_value="dummy_key"), \
             patch("ai_client.genai.Client") as mock_genai_client:
            client = AIClient(test_profile, timeout_ms=20000)
            self.assertEqual(client._timeout_ms, 20000)
            mock_genai_client.assert_called_once_with(
                api_key="dummy_key",
                http_options={"timeout": 20000}
            )

    def test_ui_20s_timeout_watchdog_and_late_response_ignore(self):
        """20秒超過時のUIタイムアウト発火、ステータス failed 更新、遅延レスポンス破棄の自動テスト"""
        from profile_dialog_ctk import ProfileSettingsDialog
        from unittest.mock import MagicMock
        import queue
        import time

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog._is_testing = True
        dialog._active_test_id = "test_uuid_123"
        dialog._test_start_time = time.perf_counter() - 21.0  # 21秒経過をシミュレート
        dialog.test_queue = queue.Queue()
        dialog.btn_conn_test = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._show_connection_result_dialog = MagicMock()
        dialog.profiles = [
            {
                "id": "prof1",
                "name": "テスト用",
                "environment": "TEST",
                "api_verification_status": "unverified",
                "last_latency": "1.00秒",
            }
        ]
        dialog.current_profile_index = 0
        dialog._get_selected_index = MagicMock(return_value=0)

        # タイムアウト監視ループ実行
        dialog._poll_test_queue()

        # 検証1: タイムアウト処理が実行されたこと
        self.assertFalse(dialog._is_testing)
        self.assertIsNone(dialog._active_test_id)
        dialog.btn_conn_test.configure.assert_called_with(state="normal", text="接続テスト")
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "failed")
        self.assertNotIn("last_latency", dialog.profiles[0])
        dialog._show_connection_result_dialog.assert_called_once()
        title, msg = dialog._show_connection_result_dialog.call_args[0][:2]
        self.assertEqual(title, "接続テスト失敗")
        self.assertIn("20秒", msg)

        # 検証2: タイムアウト後に遅延レスポンスがキューに届いても破棄され、ステータスが復活しないこと
        late_result = {"success": True, "elapsed": 25.0, "message": "遅延成功"}
        dialog.test_queue.put((late_result, dialog.profiles[0], 0, "test_uuid_123"))
        dialog._show_connection_result_dialog.reset_mock()
        dialog._on_test_finished = MagicMock()

        dialog._poll_test_queue()
        # _active_test_id が None にリセットされているため、古い id の結果は破棄され _on_test_finished は呼ばれない
        dialog._on_test_finished.assert_not_called()
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "failed")


class TestConnectionDiagnosticLogging(unittest.TestCase):
    """A2: AI接続テストの安全な診断ログの単体テスト"""

    def setUp(self):
        import tempfile
        import app_paths
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_mock_dialog(self, profile_dict):
        import queue
        from profile_dialog_ctk import ProfileSettingsDialog
        from app_logger import setup_logger
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = False
        dialog.test_queue = queue.Queue()
        dialog.btn_conn_test = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._show_connection_result_dialog = MagicMock()
        dialog.profiles = [profile_dict]
        dialog.current_profile_index = 0
        dialog._get_selected_index = MagicMock(return_value=0)
        dialog._sync_form_into_current_profile = MagicMock()
        dialog.pending_api_keys = {}
        return dialog

    def test_01_conn_test_start_diagnostic_logging(self):
        """CONN_TEST_START で安全な形式・メタ情報が記録され、実プロジェクトIDや秘密情報が含まれないこと"""
        import app_paths
        from pathlib import Path

        secret_project = "my-secret-gcp-project-98765"
        profile = {
            "id": "p_vertex",
            "name": "Vertex Test",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "gemini-2.5-flash",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "credential_ref": "ref_v1",
            "project_id": secret_project,
        }
        dialog = self._create_mock_dialog(profile)

        with patch("threading.Thread") as mock_thread_cls, \
             patch.object(dialog, "_poll_test_queue"):
            mock_thread = MagicMock()
            mock_thread_cls.return_value = mock_thread
            dialog.run_connection_test()

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("[CONN_TEST_START] env=PRODUCTION provider=vertex_ai model=gemini-2.5-flash region=asia-northeast1 project_id=SET", content)
        # 実プロジェクトIDが漏洩していないこと
        self.assertNotIn(secret_project, content)

    def test_02_conn_test_success_diagnostic_logging(self):
        """CONN_TEST_SUCCESS で処理時間が記録され、取得不能時に status=200 を推測記録しないこと"""
        import app_paths
        from pathlib import Path

        profile = {
            "id": "p_ai_studio",
            "name": "AI Studio Test",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-2.5-flash",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "ref_k1",
        }
        dialog = self._create_mock_dialog(profile)

        # 1. status_code なしの場合 (ステータス推測を行わない)
        result_without_status = {
            "success": True,
            "message": "接続テスト成功",
            "elapsed": 1.456,
        }
        dialog._on_test_finished(result_without_status, profile, 0)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("[CONN_TEST_SUCCESS] provider=google_ai_studio model=gemini-2.5-flash elapsed=1.46s", content)
        self.assertNotIn("status=200", content)

        # 2. status_code ありの場合 (明示されたステータスを記録)
        result_with_status = {
            "success": True,
            "message": "接続テスト成功",
            "elapsed": 2.10,
            "status_code": 200,
        }
        dialog._on_test_finished(result_with_status, profile, 0)

        with open(log_file, "r", encoding="utf-8") as f:
            content2 = f.read()
        self.assertIn("[CONN_TEST_SUCCESS] provider=google_ai_studio model=gemini-2.5-flash elapsed=2.10s status=200", content2)

    def test_03_conn_test_fail_diagnostic_logging(self):
        """CONN_TEST_FAIL で安全な分類と実ステータスが記録され、生の例外文字列が出力されないこと"""
        import app_paths
        from pathlib import Path

        profile = {
            "id": "p_ai_studio",
            "name": "AI Studio Test",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-2.5-flash",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "ref_k1",
        }
        dialog = self._create_mock_dialog(profile)

        raw_leak_detail = "403 Forbidden: API key AIzaSyFakeSecret123 is invalid. Url: https://generativelanguage.googleapis.com/v1beta/models"
        result_fail = {
            "success": False,
            "message": "API Error",
            "detail": raw_leak_detail,
            "error_type": "APIError",
            "status_code": 403,
            "elapsed": 0.85,
        }
        dialog._on_test_finished(result_fail, profile, 0)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("[CONN_TEST_FAIL] provider=google_ai_studio model=gemini-2.5-flash error_category=API_ERROR elapsed=0.85s status=403", content)
        # 生の例外メッセージやURLがそのまま含まれていないこと
        self.assertNotIn("AIzaSyFakeSecret123", content)
        self.assertNotIn("https://generativelanguage.googleapis.com", content)

    def test_04_ui_timeout_and_late_response_dropped_logging(self):
        """UI側の20秒タイムアウトと遅延レスポンス破棄が実際の制御フローに応じて区別して記録されること"""
        import time
        import app_paths
        from pathlib import Path

        profile = {
            "id": "p_ai_studio",
            "name": "AI Studio Test",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-2.5-flash",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "ref_k1",
        }
        dialog = self._create_mock_dialog(profile)
        dialog._is_testing = True
        dialog._active_test_id = "test_uuid_timeout_123"
        dialog._test_start_time = time.perf_counter() - 21.0

        # 1. タイムアウト発火
        dialog._poll_test_queue()

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            timeout_content = f.read()

        self.assertIn("[CONN_TEST_UI_TIMEOUT] provider=google_ai_studio model=gemini-2.5-flash timeout=20.0s", timeout_content)
        self.assertNotIn("CONN_TEST_LATE_RESPONSE_DROPPED", timeout_content)

        # 2. タイムアウト後に遅延応答がキューに到達した場合の破棄
        late_result = {"success": True, "elapsed": 25.4, "message": "遅延成功"}
        dialog.test_queue.put((late_result, profile, 0, "test_uuid_timeout_123"))

        dialog._poll_test_queue()

        with open(log_file, "r", encoding="utf-8") as f:
            late_content = f.read()

        self.assertIn("[CONN_TEST_LATE_RESPONSE_DROPPED] provider=google_ai_studio model=gemini-2.5-flash elapsed=25.40s", late_content)

    def test_05_malformed_model_and_region_safety(self):
        """モデル名やリージョンに改行や不正な文字が含まれても安全な代替文字列に置換されログ形式を破壊しないこと"""
        from profile_dialog_ctk import validate_safe_model, validate_safe_region

        # 不正文字・改行インジェクションの検証
        self.assertEqual(validate_safe_model("gemini-2.5-flash\nINJECTION"), "INVALID_MODEL_FORMAT")
        self.assertEqual(validate_safe_model("gemini flash with spaces"), "INVALID_MODEL_FORMAT")
        self.assertEqual(validate_safe_model("a" * 65), "INVALID_MODEL_FORMAT")
        self.assertEqual(validate_safe_model(""), "UNSET_MODEL")
        self.assertEqual(validate_safe_model(None), "UNSET_MODEL")
        self.assertEqual(validate_safe_model("gemini-2.5-flash.preview_01"), "gemini-2.5-flash.preview_01")

        self.assertEqual(validate_safe_region("asia-northeast1\r\nBAD", "vertex_ai"), "INVALID_REGION_FORMAT")
        self.assertEqual(validate_safe_region("asia-northeast1", "vertex_ai"), "asia-northeast1")
        self.assertEqual(validate_safe_region("asia-northeast1", "google_ai_studio"), "NONE")

    def test_06_logging_failure_does_not_abort_ui_flow(self):
        """ロガー出力で例外が発生してもUI処理や接続テスト完了処理が不適切に停止しないこと"""
        profile = {
            "id": "p_ai_studio",
            "name": "AI Studio Test",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-2.5-flash",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "ref_k1",
        }
        dialog = self._create_mock_dialog(profile)
        # ロガーが例外を発生させるようにモック
        failing_logger = MagicMock()
        failing_logger.info.side_effect = RuntimeError("Disk I/O failure on log write")
        failing_logger.warning.side_effect = RuntimeError("Disk I/O failure on log write")
        dialog.logger = failing_logger

        result = {"success": True, "elapsed": 1.23}
        # 例外が発生せず正常に完了すること
        try:
            dialog._on_test_finished(result, profile, 0)
        except Exception as e:
            self.fail(f"_on_test_finished raised unexpectedly during logging failure: {e}")

        self.assertEqual(profile["api_verification_status"], "verified")
        dialog._show_connection_result_dialog.assert_called_once()


class TestADCAuthGUI(unittest.TestCase):
    """MeSA ADC認証GUI化 (Phase 2): 最小実装の単体テスト"""

    def setUp(self):
        import tempfile
        import app_paths

        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.orig_gac = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)

        if self.orig_gac is not None:
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = self.orig_gac
        else:
            os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)

        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_mock_dialog(self, profile_dict=None):
        from profile_dialog_ctk import ProfileSettingsDialog
        from app_logger import setup_logger
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = False
        dialog._is_adc_running = False
        dialog.btn_launch_adc = MagicMock()
        dialog.btn_revoke_adc = MagicMock()
        dialog.btn_conn_test = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._update_status_display_for_current = MagicMock()
        dialog.config_manager = MagicMock()
        dialog.profiles = [profile_dict or {
            "id": "p_vertex",
            "name": "Vertex Test",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "gemini-2.5-flash",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "project_id": "test-proj",
            "api_verification_status": "verified",
        }]
        dialog.current_profile_index = 0
        dialog._get_selected_index = MagicMock(return_value=0)
        dialog._show_adc_info_dialog = MagicMock()
        dialog._show_adc_warning_dialog = MagicMock()
        dialog.after = MagicMock(side_effect=lambda ms, fn, *args: fn(*args))
        return dialog

    def test_01_cli_detection_from_path(self):
        """1. PATH環境変数からのGoogle Cloud CLI検出"""
        from profile_dialog_ctk import find_gcloud_executable
        fake_path = r"C:\fake\Google\Cloud SDK\bin\gcloud.cmd"
        with patch("shutil.which", return_value=fake_path), \
             patch("profile_dialog_ctk.validate_gcloud_executable", return_value=True):
            path, source = find_gcloud_executable()
            self.assertEqual(path, fake_path)
            self.assertEqual(source, "PATH")

    def test_02_cli_detection_from_standard_path(self):
        """2. Windows標準インストール場所からのGoogle Cloud CLI検出"""
        from profile_dialog_ctk import find_gcloud_executable
        fake_std = os.path.join(self.temp_dir.name, "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd")
        with patch("shutil.which", return_value=None), \
             patch("profile_dialog_ctk.validate_gcloud_executable", side_effect=lambda p: p == fake_std):
            path, source = find_gcloud_executable()
            self.assertEqual(path, fake_std)
            self.assertEqual(source, "STANDARD_PATH")

    def test_03_cli_not_found_prompt_and_cancel_or_browser(self):
        """3. CLI未検出時の案内・キャンセル動作および公式手順案内"""
        dialog = self._create_mock_dialog()
        # 3-A. キャンセル
        with patch("profile_dialog_ctk.find_gcloud_executable", return_value=(None, "NOT_FOUND")), \
             patch.object(dialog, "_prompt_gcloud_not_found_action", return_value="CANCEL"):
            path, source = dialog._resolve_gcloud_cli()
            self.assertIsNone(path)
            self.assertEqual(source, "CANCEL")

        # 3-B. ブラウザ案内
        with patch("profile_dialog_ctk.find_gcloud_executable", return_value=(None, "NOT_FOUND")), \
             patch.object(dialog, "_prompt_gcloud_not_found_action", return_value="BROWSER"), \
             patch("webbrowser.open") as mock_web:
            path, source = dialog._resolve_gcloud_cli()
            self.assertIsNone(path)
            self.assertEqual(source, "BROWSER")
            mock_web.assert_called_once_with("https://cloud.google.com/sdk/docs/install")

    def test_04_validation_rejections(self):
        """4. 不正なファイル名、存在しないファイル、バージョン確認失敗、タイムアウト"""
        from profile_dialog_ctk import validate_gcloud_executable
        import subprocess

        # 4-A. 不正なファイル名 (exe, bat)
        self.assertFalse(validate_gcloud_executable(r"C:\bin\gcloud.exe"))
        self.assertFalse(validate_gcloud_executable(r"C:\bin\gcloud.bat"))
        self.assertFalse(validate_gcloud_executable(None))

        # 4-B. 存在しないファイル
        with patch("os.path.isfile", return_value=False):
            self.assertFalse(validate_gcloud_executable(r"C:\bin\gcloud.cmd"))

        # 4-C. バージョン確認失敗 (exit code != 0)
        mock_proc_fail = MagicMock(returncode=1)
        with patch("os.path.isfile", return_value=True), \
             patch("subprocess.run", return_value=mock_proc_fail):
            self.assertFalse(validate_gcloud_executable(r"C:\bin\gcloud.cmd"))

        # 4-D. タイムアウト発生
        with patch("os.path.isfile", return_value=True), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="gcloud", timeout=5)):
            self.assertFalse(validate_gcloud_executable(r"C:\bin\gcloud.cmd"))

    def test_05_login_command_arguments_and_console_flags(self):
        """5. 認証コマンドの引数が正確に auth application-default login となること"""
        dialog = self._create_mock_dialog()
        fake_cli = r"C:\bin\gcloud.cmd"

        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_proc.wait.return_value = 0
            mock_popen.return_value = mock_proc

            dialog._on_launch_adc_clicked()

            mock_popen.assert_called_once()
            args, kwargs = mock_popen.call_args
            cmd_list = args[0]
            self.assertEqual(cmd_list, [fake_cli, "auth", "application-default", "login"])
            if os.name == "nt":
                self.assertEqual(kwargs.get("creationflags"), getattr(subprocess, "CREATE_NEW_CONSOLE", 0))

    def test_06_revoke_command_arguments_and_flags(self):
        """6. 解除コマンドの引数が正確に auth application-default revoke --quiet となること"""
        dialog = self._create_mock_dialog()
        fake_cli = r"C:\bin\gcloud.cmd"

        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_proc.wait.return_value = 0
            mock_popen.return_value = mock_proc

            dialog._on_revoke_adc_clicked()

            mock_popen.assert_called_once()
            args, kwargs = mock_popen.call_args
            cmd_list = args[0]
            self.assertEqual(cmd_list, [fake_cli, "auth", "application-default", "revoke", "--quiet"])

    def test_07_confirmation_cancellation_aborts_execution(self):
        """7. 認証・解除の確認ダイアログでキャンセルした場合にコマンドが起動されないこと"""
        dialog = self._create_mock_dialog()
        fake_cli = r"C:\bin\gcloud.cmd"

        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask, \
             patch("subprocess.Popen") as mock_popen:
            # 認証のキャンセル
            dialog._on_launch_adc_clicked()
            mock_popen.assert_not_called()
            mock_ask.assert_called_once()
            call_title, call_msg = mock_ask.call_args[0]
            self.assertEqual(call_title, "ADC認証の開始確認")
            self.assertIn("既存のADC認証情報がある場合、今回の認証で上書きされます", call_msg)
            self.assertIn("ブラウザ画面で、利用者自身がGoogleアカウントを使って認証を行います", call_msg)

            mock_ask.reset_mock()

            # 解除のキャンセル
            dialog._on_revoke_adc_clicked()
            mock_popen.assert_not_called()
            mock_ask.assert_called_once()
            call_title, call_msg = mock_ask.call_args[0]
            self.assertEqual(call_title, "ADC認証の解除確認")
            self.assertIn("対象の認証情報が元から存在しない場合は、状態に変化がないことがあります", call_msg)
            self.assertIn("対象となるADC認証情報を解除し、ローカルの認証情報ファイルを削除する処理を実行します", call_msg)

    def test_08_nonblocking_async_execution_and_ui_states(self):
        """8. GUIが応答不能にならない非同期処理とUI活性制御"""
        dialog = self._create_mock_dialog()
        btn_launch = MagicMock()
        btn_revoke = MagicMock()
        btn_test = MagicMock()
        dialog.btn_launch_adc = btn_launch
        dialog.btn_revoke_adc = btn_revoke
        dialog.btn_conn_test = btn_test

        # 実行中のボタン無効化
        dialog._set_adc_ui_state(running=True)
        btn_launch.configure.assert_called_with(state="disabled")
        btn_revoke.configure.assert_called_with(state="disabled")
        btn_test.configure.assert_called_with(state="disabled")

        # 完了後のボタン有効化
        dialog._set_adc_ui_state(running=False)
        btn_launch.configure.assert_called_with(state="normal")
        btn_revoke.configure.assert_called_with(state="normal")
        btn_test.configure.assert_called_with(state="normal")

    def test_09_auth_success_never_marks_verified(self):
        """9. 認証コマンドが成功しても接続確認済み(verified)にならないこと"""
        profile = {
            "id": "p_vertex",
            "name": "Vertex Test",
            "api_verification_status": "verified",
        }
        dialog = self._create_mock_dialog(profile)

        dialog._on_adc_command_completed("LOGIN", exit_code=0)

        # 認証完了のみでは verified にならず unverified になること
        self.assertEqual(profile["api_verification_status"], "unverified")
        expected_msg = (
            "ADC認証コマンドが正常終了しました。\n\n"
            "Vertex AIを利用できることを確認するには、続けて［接続テスト］を実行してください。"
        )
        dialog._show_adc_info_dialog.assert_called_once_with(
            "ADC認証コマンド完了",
            expected_msg
        )

    def test_10_revoke_success_resets_verification_status(self):
        """10. 解除成功後の接続確認状態の更新および未検証へのリセット"""
        profile = {
            "id": "p_vertex",
            "name": "Vertex Test",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "api_verification_status": "verified",
            "last_latency": "0.45秒",
        }
        dialog = self._create_mock_dialog(profile)

        dialog._on_adc_command_completed("REVOKE", exit_code=0)

        self.assertEqual(profile["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", profile)
        dialog.config_manager.save_profiles.assert_called_once()
        expected_msg = (
            "ADC認証解除コマンドが正常終了しました。\n\n"
            "Google Cloud CLIが管理するローカルADC認証情報の解除処理が完了しました。\n\n"
            "※ GOOGLE_APPLICATION_CREDENTIALS などで別途指定された認証情報は、この操作では解除されません。\n\n"
            "接続状態を未検証に戻しました。"
        )
        dialog._show_adc_info_dialog.assert_called_once_with(
            "ADC認証解除コマンド完了",
            expected_msg
        )

    def test_11_gac_env_warning_in_confirmation(self):
        """11. GOOGLE_APPLICATION_CREDENTIALSが設定されている場合の注意表示"""
        dialog = self._create_mock_dialog()
        secret_gac = r"C:\super_secret_dir\service_account_cred.json"
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = secret_gac

        captured_messages = []
        def fake_askyesno(title, message, **kwargs):
            captured_messages.append((title, message))
            return False

        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(r"C:\bin\gcloud.cmd", "PATH")), \
             patch("ctk_messagebox.ask_yes_no", side_effect=fake_askyesno):
            dialog._on_launch_adc_clicked()
            dialog._on_revoke_adc_clicked()

        self.assertEqual(len(captured_messages), 2)
        login_title, login_msg = captured_messages[0]
        self.assertEqual(login_title, "ADC認証の開始確認")
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS環境変数が設定されているため", login_msg)
        self.assertNotIn(secret_gac, login_msg)

        revoke_title, revoke_msg = captured_messages[1]
        self.assertEqual(revoke_title, "ADC認証の解除確認")
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS環境変数が設定されているため", revoke_msg)
        self.assertNotIn(secret_gac, revoke_msg)

    def test_12_diagnostic_logging_zero_leakage(self):
        """12. 診断ログにフルパス、生の例外、標準出力、標準エラー出力が漏れないこと"""
        import app_paths
        from pathlib import Path

        secret_user_path = r"C:\Users\SecretDrYamada\AppData\Local\Google\Cloud SDK\bin\gcloud.cmd"
        dialog = self._create_mock_dialog()

        # 検出・開始・完了ログの記録
        dialog._log_adc_diagnostic_event("ADC_CLI_DETECTED", source="PATH")
        dialog._log_adc_diagnostic_event("ADC_AUTH_START", action="LOGIN", source="PATH")
        dialog._log_adc_diagnostic_event("ADC_AUTH_COMPLETED", action="LOGIN", exit_code=0)
        dialog._log_adc_diagnostic_event("ADC_REVOKE_COMPLETED", action="REVOKE", exit_code=0)

        log_file = Path(app_paths.get_logs_dir()) / "app.log"
        with open(log_file, "r", encoding="utf-8") as f:
            log_content = f.read()

        # 固定イベントコードが記録されていること
        self.assertIn("[ADC_CLI_DETECTED] source=PATH gac_env=UNSET", log_content)
        self.assertIn("[ADC_AUTH_START] action=LOGIN source=PATH gac_env=UNSET", log_content)
        self.assertIn("[ADC_AUTH_COMPLETED] action=LOGIN exit_code=0 gac_env=UNSET", log_content)
        self.assertIn("[ADC_REVOKE_COMPLETED] action=REVOKE exit_code=0 gac_env=UNSET", log_content)

        # ユーザー名やフルパスが含まれないこと
        self.assertNotIn("SecretDrYamada", log_content)
        self.assertNotIn(secret_user_path, log_content)




class TestProfileModelPersistence(unittest.TestCase):
    """
    ISSUE-A01: プロファイル設定（モデル名）の永続化・即時巻き戻り防止・A01結合検証
    """
    def setUp(self):
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog_mock(self):
        import copy
        from app_logger import setup_logger
        from profile_dialog_ctk import ProfileSettingsDialog
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}
        dialog.on_profile_activated = None
        dialog.logger = setup_logger()
        dialog.current_profile_index = 0

        dialog.profiles = [
            {
                "id": "test_p1",
                "name": "TEST - AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_test_123",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "unset",
            },
            {
                "id": "prod_p2",
                "name": "本番環境 - Vertex AI",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "prod-proj",
                "is_active": False,
                "api_verification_status": "unset",
            },
        ]
        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)

        # Mock widgets
        dialog.edit_name = MagicMock()
        dialog.edit_name.get.return_value = "TEST - AI Studio"

        dialog.combo_env = MagicMock()
        dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"

        dialog.combo_provider = MagicMock()
        dialog.combo_provider.get.return_value = "Google AI Studio"

        # Mock CTkEntry for edit_model
        model_storage = {"val": "gemini-3.5-flash-lite"}
        def model_get():
            return model_storage["val"]
        def model_delete(s, e):
            model_storage["val"] = ""
        def model_insert(idx, text):
            model_storage["val"] = text

        dialog.edit_model = MagicMock()
        dialog.edit_model.get.side_effect = model_get
        dialog.edit_model.delete.side_effect = model_delete
        dialog.edit_model.insert.side_effect = model_insert
        dialog._model_storage = model_storage

        dialog.combo_region = MagicMock()
        dialog.combo_region.get.return_value = ""

        dialog.edit_project = MagicMock()
        dialog.edit_project.get.return_value = ""

        dialog.edit_apikey = MagicMock()
        dialog.edit_apikey.get.return_value = ""

        dialog.lbl_provider_fixed = MagicMock()
        dialog.lbl_region_title = MagicMock()
        dialog.lbl_auth_type = MagicMock()
        dialog.lbl_project_title = MagicMock()
        dialog.project_frame = MagicMock()
        dialog.lbl_apikey_title = MagicMock()
        dialog._update_status_display_for_current = MagicMock()
        dialog._update_activate_button_state = MagicMock()
        dialog._get_selected_index = MagicMock(return_value=0)
        dialog._get_current_region_code = MagicMock(return_value="")

        dialog.config_manager = MagicMock()
        return dialog

    def test_01_model_change_in_gui_and_save_profiles(self):
        """1-3. TESTプロファイルのモデル名を gemini-3.5-flash に変更し保存"""
        dialog = self._create_dialog_mock()
        # ユーザーが入力を変更
        dialog._model_storage["val"] = "gemini-3.5-flash"
        dialog._on_model_text_changed()

        # メモリ上のオブジェクトに即座に反映されること
        self.assertEqual(dialog.profiles[0]["model"], "gemini-3.5-flash")

        # 保存実行
        dialog._commit_storage()

        # save_profiles に渡されたデータが gemini-3.5-flash であること
        dialog.config_manager.save_profiles.assert_called_once()
        saved_list = dialog.config_manager.save_profiles.call_args[0][0]
        self.assertEqual(saved_list[0]["model"], "gemini-3.5-flash")
        self.assertEqual(saved_list[0]["environment"], "TEST")
        # PROD側が巻き込まれて改変されていないこと
        self.assertEqual(saved_list[1]["model"], "gemini-3.5-flash")
        self.assertEqual(saved_list[1]["region"], "asia-northeast1")

    def test_02_load_profile_into_form_does_not_revert_model(self):
        """4-5. 保存後の gemini-3.5-flash をフォームに読み込んでも flash-lite に巻き戻らない"""
        dialog = self._create_dialog_mock()
        dialog.profiles[0]["model"] = "gemini-3.5-flash"

        dialog._load_profile_into_form(0)

        # フォームの edit_model が gemini-3.5-flash を維持していること
        self.assertEqual(dialog.edit_model.get(), "gemini-3.5-flash")

    def test_03_provider_and_env_changed_preserves_custom_model(self):
        """プロバイダーや環境の表示切り替えで設定済みモデル名が勝手に上書きされないこと"""
        dialog = self._create_dialog_mock()
        dialog._model_storage["val"] = "gemini-3.5-flash"

        # Google AI Studio 選択イベント
        dialog._on_provider_changed("Google AI Studio")
        self.assertEqual(dialog.edit_model.get(), "gemini-3.5-flash")

        # Vertex AI 選択イベント
        dialog._on_provider_changed("Vertex AI")
        self.assertEqual(dialog.edit_model.get(), "gemini-3.5-flash")

        # 空欄の場合のみデフォルト値が補完されること
        dialog._model_storage["val"] = ""
        dialog._on_provider_changed("Google AI Studio")
        self.assertEqual(dialog.edit_model.get(), DEFAULT_TEST_MODEL)

        dialog._model_storage["val"] = ""
        dialog._on_provider_changed("Vertex AI")
        self.assertEqual(dialog.edit_model.get(), DEFAULT_TEST_MODEL)

    def test_04_profile_switching_preserves_custom_model(self):
        """6. プロファイル切り替え時にモデル名が維持されること"""
        dialog = self._create_dialog_mock()
        dialog.profiles[0]["model"] = "gemini-3.5-flash"

        # PRODプロファイル (index 1) に切り替え
        dialog.current_profile_index = 0
        dialog._load_profile_into_form(1)
        self.assertEqual(dialog.edit_model.get(), "gemini-3.5-flash")

        # TESTプロファイル (index 0) に戻る
        dialog._load_profile_into_form(0)
        self.assertEqual(dialog.edit_model.get(), "gemini-3.5-flash")

    def test_05_cancel_discards_changes(self):
        """7. キャンセル時は未保存の変更が破棄されること"""
        dialog = self._create_dialog_mock()
        dialog._model_storage["val"] = "gemini-1.5-pro-custom"
        dialog.grab_release = MagicMock()
        dialog.destroy = MagicMock()

        with patch("tkinter.messagebox.askyesno", return_value=True):
            dialog.on_cancel_and_close()

        # save_profiles が呼び出されていないこと
        dialog.config_manager.save_profiles.assert_not_called()
        dialog.destroy.assert_called_once()

    def test_06_full_dpapi_and_atomic_write_roundtrip(self):
        """8, 10, 11, 12. A01 storage_utils atomic_write と DPAPI による完全永続化と復号"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        self.assertEqual(profiles[0]["model"], DEFAULT_TEST_MODEL)

        # モデル名を変更
        profiles[0]["model"] = "gemini-1.5-pro-custom"
        cm.save_profiles(profiles)

        # ファイルが DPAPI ヘッダー付きで暗号化保存されていること
        with open(cm.profiles_path, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(DPAPI_HEADER))
        self.assertNotIn(b"gemini-1.5-pro-custom", raw)  # 暗号化されていること

        # 復号して読み込み
        reloaded, status, _ = cm.load_profiles_with_status()
        self.assertEqual(status, "ok")
        self.assertEqual(reloaded[0]["model"], "gemini-1.5-pro-custom")
        self.assertEqual(reloaded[0]["environment"], "TEST")
        self.assertEqual(reloaded[1]["model"], DEFAULT_PRODUCTION_MODEL)
        self.assertEqual(reloaded[1]["region"], "asia-northeast1")

    def test_07_save_failure_preserves_original_file(self):
        """9. 保存失敗時に元の profiles.dat が破損せず完全に保護されること"""
        import copy
        cm = ConfigManager()
        initial_profiles = cm.load_profiles()
        cm.save_profiles(initial_profiles)

        with open(cm.profiles_path, "rb") as f:
            orig_bytes = f.read()

        modified = copy.deepcopy(initial_profiles)
        modified[0]["model"] = "gemini-3.5-flash"

        with patch("config_manager.atomic_write_bytes", side_effect=IOError("Simulated disk error")):
            with self.assertRaises(ProfileSecurityError):
                cm.save_profiles(modified)

        # 元のファイルが完全に同一の内容で残っていること
        with open(cm.profiles_path, "rb") as f:
            cur_bytes = f.read()
        self.assertEqual(orig_bytes, cur_bytes)


class TestInitialStartupUnconfiguredProfiles(unittest.TestCase):
    """初回起動時のプロファイル自動選択解除（双方 is_active=False）と明示的選択・永続化の検証"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_01_clean_startup_creates_both_profiles_inactive(self):
        """1-4. 初回起動時にTEST・PRODUCTION双方が作成され、双方が is_active=False でアクティブプロファイルが存在しないこと"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        self.assertEqual(len(profiles), 2, "デフォルトプロファイルは2件作成されること")
        self.assertEqual(profiles[0]["environment"], "TEST")
        self.assertFalse(profiles[0]["is_active"], "初回起動時TESTは非アクティブ (is_active=False)")
        self.assertEqual(profiles[1]["environment"], "PRODUCTION")
        self.assertFalse(profiles[1]["is_active"], "初回起動時PRODUCTIONは非アクティブ (is_active=False)")

        active_count = sum(1 for p in profiles if p.get("is_active"))
        self.assertEqual(active_count, 0, "初回起動時はアクティブプロファイルが0件であること")

    def test_02_dialog_fallback_creates_both_profiles_inactive(self):
        """ProfileSettingsDialog._create_default_profile_list でも双方が is_active=False で作成されること"""
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog._create_default_profile_list()
        self.assertEqual(len(dialog.profiles), 2)
        self.assertFalse(dialog.profiles[0]["is_active"])
        self.assertFalse(dialog.profiles[1]["is_active"])

    def test_03_clean_startup_main_app_unconfigured_and_recording_blocked(self):
        """5, 6. 初回起動時のメイン画面が UNCONFIGURED となり、録音開始がブロックされること"""
        app = MeSAPrototypeApp(records_dir=os.path.join(self.temp_dir.name, "records"))
        app.withdraw()
        app.update_header()

        self.assertEqual(app.current_env, "UNCONFIGURED")
        self.assertIn("未設定", app.header_label.cget("text"))
        self.assertIn("録音不可", app.btn_start_record.cget("text"))

        is_ready, err_title, err_message, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertEqual(err_title, "録音開始エラー (接続環境未設定)")

    def test_04_clean_startup_transmission_blocked(self):
        """7. 初回起動直後のAI送信がブロックされ元音声が保護されること"""
        rec_dir = os.path.join(self.temp_dir.name, "records")
        os.makedirs(rec_dir, exist_ok=True)
        app = MeSAPrototypeApp(records_dir=rec_dir)
        app.withdraw()
        app.update_header()

        wav_path = os.path.join(rec_dir, "test_audio.wav")
        with open(wav_path, "wb") as f:
            f.write(b"dummy_wav_content")

        with patch("tkinter.messagebox.showerror") as mock_err:
            app._start_transmission_thread(wav_path, send_mode="normal", is_external=False)
            mock_err.assert_called_once()
            self.assertIn("アクティブな接続プロファイルが設定されていません", mock_err.call_args[0][1])

        # 元ファイルが保持されていること
        self.assertTrue(os.path.exists(wav_path))

    def test_05_explicit_selection_and_saving_activates_test_profile(self):
        """8. TESTプロファイルを明示的に選択・保存するとTEST環境が有効になること"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        profiles[0]["is_active"] = True
        profiles[1]["is_active"] = False
        cm.save_profiles(profiles)

        reloaded = cm.load_profiles()
        self.assertTrue(reloaded[0]["is_active"])
        self.assertFalse(reloaded[1]["is_active"])

        app = MeSAPrototypeApp(records_dir=os.path.join(self.temp_dir.name, "records"))
        app.withdraw()
        app.update_header()
        self.assertEqual(app.current_env, "TEST")

    def test_06_explicit_selection_and_saving_activates_prod_profile(self):
        """9. PRODUCTIONプロファイルを明示的に選択・保存するとPRODUCTION環境が有効になること"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        profiles[0]["is_active"] = False
        profiles[1]["is_active"] = True
        cm.save_profiles(profiles)

        reloaded = cm.load_profiles()
        self.assertFalse(reloaded[0]["is_active"])
        self.assertTrue(reloaded[1]["is_active"])

        app = MeSAPrototypeApp(records_dir=os.path.join(self.temp_dir.name, "records"))
        app.withdraw()
        app.update_header()
        self.assertEqual(app.current_env, "PRODUCTION")

    def test_07_existing_active_profile_persists_across_restarts(self):
        """10. 一度保存されたアクティブプロファイル状態が再起動後も厳格に維持されること"""
        cm1 = ConfigManager()
        profiles = cm1.load_profiles()
        profiles[0]["is_active"] = True
        cm1.save_profiles(profiles)

        cm2 = ConfigManager()
        reloaded = cm2.load_profiles()
        self.assertTrue(reloaded[0]["is_active"])
        self.assertFalse(reloaded[1]["is_active"])

    def test_08_existing_user_profiles_not_overwritten_by_initialize_defaults(self):
        """11. 既に profiles.dat を持つ既存利用者の設定（TESTがTrue）が勝手に非アクティブ化されないこと"""
        cm1 = ConfigManager()
        existing_profiles = [
            {
                "id": "user_prof_1",
                "name": "User Custom TEST",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "user_cred_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            },
            {
                "id": "user_prof_2",
                "name": "User Custom PROD",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "user-proj-123",
                "is_active": False,
                "api_verification_status": "verified",
            },
        ]
        cm1.save_profiles(existing_profiles)

        # 既存利用者が再度アプリを起動したシミュレーション
        cm2 = ConfigManager()
        reloaded = cm2.load_profiles()
        self.assertEqual(len(reloaded), 2)
        self.assertEqual(reloaded[0]["name"], "User Custom TEST")
        self.assertTrue(reloaded[0]["is_active"], "既存利用者の is_active=True は維持されること")
        self.assertEqual(reloaded[0]["model"], "gemini-3.5-flash")

    def test_09_hmac_vault_clean_initialization_independent_of_profiles_active_state(self):
        """12. 初回起動時のHMACキー初期化判定がプロファイルのアクティブ状態に依存せず正常に行われること"""
        from key_vault_manager import KeyringVaultManager, DetectionDecision
        from app_paths import get_config_dir, get_records_dir, get_keyring_service_name

        config_dir = str(get_config_dir())
        records_dir = str(get_records_dir())
        os.makedirs(config_dir, exist_ok=True)
        os.makedirs(records_dir, exist_ok=True)

        vault = KeyringVaultManager(get_keyring_service_name())
        decision = vault.evaluate_initial_setup_state(
            config_dir=config_dir,
            records_dir=records_dir,
            keys_exist=False,
        )
        self.assertEqual(decision, DetectionDecision.INITIAL_CLEAN_SETUP, "初回クリーン判定が正常に行われること")


class TestIssueA04ADCFormPersistenceProtection(unittest.TestCase):
    """ISSUE-A04: ADC認証操作完了時の未保存フォーム自動永続化防止テスト"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

        self.config_manager = ConfigManager()

        self.initial_profiles = [
            {
                "id": "test_prof_1",
                "name": "TEST AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_test_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            },
            {
                "id": "prod_prof_1",
                "name": "PROD Vertex",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "original-gcp-project",
                "is_active": False,
                "api_verification_status": "verified",
                "last_latency": "0.32秒",
            },
        ]
        self.config_manager.save_profiles(self.initial_profiles)

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog(self, profiles=None):
        from profile_dialog_ctk import ProfileSettingsDialog
        from app_logger import setup_logger

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = False
        dialog._is_adc_running = False
        dialog.config_manager = self.config_manager
        dialog.profiles = copy.deepcopy(profiles or self.initial_profiles)
        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)
        dialog.current_profile_index = 1
        dialog._get_selected_index = MagicMock(side_effect=lambda: dialog.current_profile_index)
        dialog.pending_api_keys = {}
        dialog.pending_delete_credentials = set()
        dialog.on_profile_activated = None

        dialog.edit_name = MagicMock()
        dialog.edit_name.get.side_effect = lambda: dialog.profiles[dialog.current_profile_index].get("name", "")
        dialog.edit_name.insert.side_effect = lambda idx, text: dialog.profiles[dialog.current_profile_index].update({"name": text})
        dialog.edit_name.delete.side_effect = lambda s, e: dialog.profiles[dialog.current_profile_index].update({"name": ""})

        dialog.edit_model = MagicMock()
        dialog.edit_model.get.side_effect = lambda: dialog.profiles[dialog.current_profile_index].get("model", "")
        dialog.edit_model.insert.side_effect = lambda idx, text: dialog.profiles[dialog.current_profile_index].update({"model": text})
        dialog.edit_model.delete.side_effect = lambda s, e: dialog.profiles[dialog.current_profile_index].update({"model": ""})

        dialog.edit_project = MagicMock()
        dialog.edit_project.get.side_effect = lambda: dialog.profiles[dialog.current_profile_index].get("project_id", "")
        dialog.edit_project.insert.side_effect = lambda idx, text: dialog.profiles[dialog.current_profile_index].update({"project_id": text})
        dialog.edit_project.delete.side_effect = lambda s, e: dialog.profiles[dialog.current_profile_index].update({"project_id": ""})

        dialog.edit_apikey = MagicMock()
        dialog.edit_apikey.get.return_value = ""

        dialog.combo_env = MagicMock()
        dialog.combo_env.get.side_effect = lambda: "本番環境 (Vertex AI 国内限定)" if dialog.profiles[dialog.current_profile_index].get("environment") == "PRODUCTION" else "テスト環境 (実験・プロンプト検証)"
        dialog.combo_env.set.side_effect = lambda val: dialog.profiles[dialog.current_profile_index].update({"environment": "PRODUCTION" if "本番環境" in val else "TEST"})

        dialog.combo_provider = MagicMock()
        dialog.combo_provider.get.side_effect = lambda: (
            "AmiVoice (nolog) + Amazon Bedrock（国内ZDR推奨）"
            if dialog.profiles[dialog.current_profile_index].get("provider") == "amivoice_bedrock"
            else ("Vertex AI" if dialog.profiles[dialog.current_profile_index].get("provider") == "vertex_ai" else "Google AI Studio")
        )
        dialog.combo_provider.set.side_effect = lambda val: dialog.profiles[dialog.current_profile_index].update({
            "provider": (
                "amivoice_bedrock"
                if "AmiVoice" in val
                else ("vertex_ai" if "Vertex AI" in val else "google_ai_studio")
            )
        })

        dialog.combo_region = MagicMock()
        dialog.combo_region.get.side_effect = lambda: dialog.profiles[dialog.current_profile_index].get("region", "asia-northeast1")
        dialog.combo_region.set.side_effect = lambda val: dialog.profiles[dialog.current_profile_index].update({"region": val})

        dialog.lbl_provider_fixed = MagicMock()
        dialog.lbl_region_title = MagicMock()
        dialog.lbl_auth_type = MagicMock()
        dialog.lbl_project_title = MagicMock()
        dialog.project_frame = MagicMock()
        dialog.lbl_apikey_title = MagicMock()
        dialog.lbl_adc_action_title = MagicMock()
        dialog.adc_action_frame = MagicMock()
        dialog.profile_listbox = MagicMock()
        dialog.btn_activate = MagicMock()
        dialog._update_activate_button_state = MagicMock()

        dialog.btn_launch_adc = MagicMock()
        dialog.btn_revoke_adc = MagicMock()
        dialog.btn_conn_test = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog._draw_api_status_dot = MagicMock()

        def fake_refresh_profile_list(selected_row=None, reload_form=True):
            if selected_row is not None and 0 <= selected_row < len(dialog.profiles):
                dialog.current_profile_index = selected_row
        dialog._refresh_profile_list = MagicMock(side_effect=fake_refresh_profile_list)

        dialog._update_status_display_for_current = MagicMock()
        dialog._show_adc_info_dialog = MagicMock()
        dialog._show_adc_warning_dialog = MagicMock()
        dialog.grab_release = MagicMock()
        dialog.destroy = MagicMock()
        dialog.after = MagicMock(side_effect=lambda ms, fn, *args: fn(*args))
        return dialog

    def test_a04_01_model_edit_not_persisted_on_adc_login_completion(self):
        """1. モデル名の未保存編集がADCログイン完了時に永続化されないこと"""
        dialog = self._create_dialog()
        # ユーザーがPRODのモデル名をフォーム上で編集
        dialog.profiles[1]["model"] = "gemini-3.5-pro-unsaved-test"

        # ADCログイン完了コールバックが実行される
        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        # ディスクからプロファイルを再読込して検証
        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(
            prod_disk["model"],
            "gemini-2.5-flash",
            "ディスク上のモデル名は未保存編集値ではなく元の値のままであること",
        )
        # ただしメモリ上（ダイアログ編集中）はユーザーの入力が維持されること
        self.assertEqual(dialog.profiles[1]["model"], "gemini-3.5-pro-unsaved-test")

    def test_a04_02_project_id_edit_not_persisted_on_adc_login_completion(self):
        """2. プロジェクトIDの未保存編集が永続化されないこと"""
        dialog = self._create_dialog()
        # ユーザーがプロジェクトIDをフォーム上で編集
        dialog.profiles[1]["project_id"] = "unsaved-new-project-id"

        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(
            prod_disk["project_id"],
            "original-gcp-project",
            "ディスク上のプロジェクトIDは未保存編集値ではなく元の値のままであること",
        )
        self.assertEqual(dialog.profiles[1]["project_id"], "unsaved-new-project-id")

    def test_a04_03_region_and_name_edits_not_persisted(self):
        """3. リージョン・プロファイル名等の未保存編集が永続化されないこと"""
        dialog = self._create_dialog()
        dialog.profiles[1]["name"] = "Unsaved PROD Name"
        dialog.profiles[1]["region"] = "asia-northeast2"

        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(prod_disk["name"], "PROD Vertex")
        self.assertEqual(prod_disk["region"], "asia-northeast1")

    def test_a04_04_adc_revoke_completion_does_not_persist_unsaved_form(self):
        """4. ADCログアウト完了時にも未保存編集が永続化されないこと"""
        dialog = self._create_dialog()
        dialog.profiles[1]["model"] = "gemini-exp-revoke-test"
        dialog.profiles[1]["project_id"] = "revoke-unsaved-proj"

        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(prod_disk["model"], "gemini-2.5-flash")
        self.assertEqual(prod_disk["project_id"], "original-gcp-project")

    def test_a04_05_no_wholesale_save_profiles_call_on_adc_completed(self):
        """5. ADC完了コールバックから全体保存 (self.profiles の直接保存) が実行されないこと"""
        dialog = self._create_dialog()
        with patch.object(self.config_manager, "save_profiles", wraps=self.config_manager.save_profiles) as mock_save:
            dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")
            mock_save.assert_called_once()
            passed_arg = mock_save.call_args[0][0]
            # 渡されたリストは dialog.profiles そのものではないこと (完全分離)
            self.assertIsNot(passed_arg, dialog.profiles)

    def test_a04_06_target_profile_id_maintained_through_async_execution(self):
        """6. ADC操作開始時の対象プロファイルIDが完了時まで維持されること"""
        dialog = self._create_dialog()
        fake_cli = r"C:\bin\gcloud.cmd"
        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("subprocess.Popen") as mock_popen, \
             patch.object(dialog, "_on_adc_command_completed") as mock_completed:
            mock_proc = MagicMock()
            mock_proc.wait.return_value = 0
            mock_popen.return_value = mock_proc

            dialog.current_profile_index = 1
            dialog._get_selected_index.return_value = 1
            dialog._on_launch_adc_clicked()

            mock_completed.assert_called_once_with("LOGIN", 0, "prod_prof_1")

    def test_a04_07_switching_active_profile_during_adc_does_not_affect_other_profile(self):
        """7. ADC処理中に別プロファイルを選択しても、別プロファイルが更新されないこと"""
        dialog = self._create_dialog()
        # PRODで開始されたADCが実行中に、UI上でTESTプロファイル(idx=0)に切り替えられたシミュレーション
        dialog.current_profile_index = 0
        dialog._get_selected_index.return_value = 0

        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        # TESTプロファイル(idx=0)の状態が verified のまま維持されていること
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "verified")
        # 対象のPRODプロファイル(idx=1)のみが unverified に更新されていること
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")

        # ディスク上も同様にTESTは verified、PRODは unverified であること
        saved_on_disk = self.config_manager.load_profiles()
        self.assertEqual(saved_on_disk[0]["api_verification_status"], "verified")
        self.assertEqual(saved_on_disk[1]["api_verification_status"], "unverified")

    def test_a04_08_target_profile_deleted_during_adc_aborts_safely(self):
        """8. 対象プロファイルが削除された場合、安全に処理が中断され他プロファイルを誤更新しないこと"""
        dialog = self._create_dialog()
        # ADC実行中に対象プロファイルが削除され、TESTプロファイルのみになった場合
        dialog.profiles = [dialog.profiles[0]]
        dialog.current_profile_index = 0
        dialog._get_selected_index.return_value = 0

        with patch.object(self.config_manager, "save_profiles") as mock_save:
            dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")
            # 存在しないIDのためディスク更新は行われないこと
            mock_save.assert_not_called()
        # TESTプロファイルの状態は変更されないこと
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "verified")

    def test_a04_09_adc_failure_or_cancellation_maintains_safe_status(self):
        """9. ADC失敗・キャンセル時に誤った認証状態 (verified) を設定しないこと"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("LOGIN", exit_code=1, target_profile_id="prod_prof_1")

        # 失敗・キャンセル時でも安全側に倒し unverified になること (決して verified にならない)
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")
        saved_on_disk = self.config_manager.load_profiles()
        self.assertEqual(saved_on_disk[1]["api_verification_status"], "unverified")

    def test_a04_10_explicit_save_and_close_persists_form_edits(self):
        """10. 明示的な「保存して閉じる」ではフォーム編集内容が保存されること"""
        dialog = self._create_dialog()
        dialog.profiles[1]["model"] = "gemini-2.5-flash-saved"
        dialog.profiles[1]["project_id"] = "new-saved-project"

        # 明示的な保存処理を呼び出し
        with patch("profile_dialog_ctk.messagebox.showinfo"):
            dialog._commit_storage()

        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(prod_disk["model"], "gemini-2.5-flash-saved")
        self.assertEqual(prod_disk["project_id"], "new-saved-project")

    def test_a04_11_cancel_and_close_discards_unsaved_form_edits(self):
        """11. 「キャンセル」・「×」では未保存フォーム編集が残らないこと"""
        dialog = self._create_dialog()
        dialog.profiles[1]["model"] = "gemini-unsaved-should-be-discarded"

        # キャンセルで閉じる (変更破棄ダイアログで「はい(True)」を選択)
        with patch("ctk_messagebox.ask_yes_no", return_value=True):
            dialog.on_cancel_and_close()

        # ディスク上は元のモデル名のままであること
        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(prod_disk["model"], "gemini-2.5-flash")

    def test_a04_12_adc_revoke_status_consistent_with_external_state(self):
        """12. ADCログアウト後の認証状態表示が実際の状態と矛盾しないこと (ディスク上も unverified)"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        # メモリ上およびディスク上のいずれも unverified に失効していること
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[1])

        saved_on_disk = self.config_manager.load_profiles()
        prod_disk = next(p for p in saved_on_disk if p["id"] == "prod_prof_1")
        self.assertEqual(prod_disk["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", prod_disk)

    def test_a04_13_b01_fail_closed_not_bypassed_on_adc_completed(self):
        """13. B01のFail-Closedを迂回しないこと (破損状態ではディスク保存拒絶)"""
        dialog = self._create_dialog()
        # profiles.dat を故意に破損させる
        with open(self.config_manager.profiles_path, "wb") as f:
            f.write(b"CORRUPTED_RAW_DATA_NOT_JSON")

        self.config_manager._profiles_status = None
        self.config_manager.load_profiles_with_status()
        self.assertFalse(self.config_manager.is_profiles_save_permitted())

        # ADC完了処理を実行
        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        # 破損した元ファイルが上書きされず保全されていること (Fail-Closed)
        with open(self.config_manager.profiles_path, "rb") as f:
            content = f.read()
        self.assertEqual(content, b"CORRUPTED_RAW_DATA_NOT_JSON")

    def test_a04_14_credentials_and_hmac_keys_untouched(self):
        """14. APIキー・HMACキー等の資格情報を削除・変更しないこと"""
        dialog = self._create_dialog()
        dialog.pending_api_keys["cred_test_1"] = "new_key_in_buffer"
        dialog.pending_delete_credentials.add("some_old_cred")

        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id="prod_prof_1")

        # 保留中の資格情報キューが消去・適用されず維持されていること
        self.assertIn("cred_test_1", dialog.pending_api_keys)
        self.assertIn("some_old_cred", dialog.pending_delete_credentials)

    def test_a04_15_new_profile_maintains_production_and_form_values_after_adc_completion(self):
        """15. 新規追加プロファイルでPRODUCTION選択・モデル・プロジェクトID入力後、未保存ADC完了でも表示・値が維持されること"""
        dialog = self._create_dialog()

        # 1. 新規プロファイルの追加 (初期はTEST)
        dialog.add_profile()
        self.assertEqual(dialog.current_profile_index, 2)
        new_prof = dialog.profiles[2]
        new_prof_id = new_prof["id"]
        self.assertEqual(new_prof["environment"], "TEST")

        # 2. 環境種別をPRODUCTIONに変更
        dialog._on_env_changed("本番環境 (Vertex AI 国内限定)")
        self.assertEqual(new_prof["environment"], "PRODUCTION")
        self.assertEqual(new_prof["provider"], "vertex_ai")
        self.assertEqual(new_prof["auth_type"], "adc")

        # 3. モデル名・プロジェクトIDを入力
        dialog.edit_model.delete(0, "end")
        dialog.edit_model.insert(0, "gemini-test-unsaved")
        dialog._on_model_text_changed()

        dialog.edit_project.delete(0, "end")
        dialog.edit_project.insert(0, "my-test-proj-unsaved")
        dialog._on_project_text_changed()

        self.assertEqual(new_prof["model"], "gemini-test-unsaved")
        self.assertEqual(new_prof["project_id"], "my-test-proj-unsaved")

        # 4. 「保存して閉じる」を押さずにADC認証を実行
        fake_cli = r"C:\bin\gcloud.cmd"
        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_proc.wait.return_value = 0
            mock_popen.return_value = mock_proc

            dialog._on_launch_adc_clicked()

        # 5. ADC認証完了 (exit_code=0)
        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id=new_prof_id)

        # 6. 検証:
        # a. 選択中プロファイルが新規追加プロファイル(index 2)であること
        self.assertEqual(dialog.current_profile_index, 2)
        # b. 表示環境種別がTESTに戻らず本番環境(PRODUCTION)であること
        self.assertEqual(dialog.combo_env.get(), "本番環境 (Vertex AI 国内限定)")
        # c. メモリ上の環境種別がPRODUCTIONであること
        self.assertEqual(dialog.profiles[2]["environment"], "PRODUCTION")
        self.assertEqual(dialog.profiles[2]["provider"], "vertex_ai")
        # d. 入力したモデル名・プロジェクトIDがフォーム上およびメモリ上に残っていること
        self.assertEqual(dialog.profiles[2]["model"], "gemini-test-unsaved")
        self.assertEqual(dialog.profiles[2]["project_id"], "my-test-proj-unsaved")
        self.assertEqual(dialog.edit_model.get(), "gemini-test-unsaved")
        self.assertEqual(dialog.edit_project.get(), "my-test-proj-unsaved")

    def test_a04_16_adc_failure_and_cancellation_maintains_selected_env_and_form_values(self):
        """16. ADC認証が失敗またはキャンセルされた場合でも、選択環境・未保存入力値が維持され安全なステータスとなること"""
        dialog = self._create_dialog()

        # 新規追加し、PRODUCTION設定およびモデル・プロジェクトID入力
        dialog.add_profile()
        new_prof_id = dialog.profiles[2]["id"]
        dialog._on_env_changed("本番環境 (Vertex AI 国内限定)")
        dialog.edit_model.delete(0, "end")
        dialog.edit_model.insert(0, "gemini-test-fail")
        dialog._on_model_text_changed()
        dialog.edit_project.delete(0, "end")
        dialog.edit_project.insert(0, "my-test-proj-fail")
        dialog._on_project_text_changed()

        # ADC失敗 (exit_code=1)
        dialog._on_adc_command_completed("LOGIN", exit_code=1, target_profile_id=new_prof_id)

        # 検証
        self.assertEqual(dialog.current_profile_index, 2)
        self.assertEqual(dialog.combo_env.get(), "本番環境 (Vertex AI 国内限定)")
        self.assertEqual(dialog.profiles[2]["environment"], "PRODUCTION")
        self.assertEqual(dialog.profiles[2]["model"], "gemini-test-fail")
        self.assertEqual(dialog.profiles[2]["project_id"], "my-test-proj-fail")
        self.assertEqual(dialog.edit_model.get(), "gemini-test-fail")
        self.assertEqual(dialog.edit_project.get(), "my-test-proj-fail")
        # 認証ステータスが verified にならず unverified であること
        self.assertEqual(dialog.profiles[2]["api_verification_status"], "unverified")

        # ディスク上に新規プロファイルが保存されていないこと
        saved = self.config_manager.load_profiles()
        self.assertEqual(len(saved), 2)
        self.assertNotIn(new_prof_id, [p["id"] for p in saved])

    def test_a04_17_profile_switch_during_adc_maintains_latest_selection_and_targets_initial_profile(self):
        """17. ADC処理中に別プロファイルへ切り替えた場合、最新の選択状態が維持され開始時プロファイルのみ更新されること"""
        dialog = self._create_dialog()

        # 新規追加 (index 2)
        dialog.add_profile()
        new_prof_id = dialog.profiles[2]["id"]
        dialog._on_env_changed("本番環境 (Vertex AI 国内限定)")
        dialog.edit_model.delete(0, "end")
        dialog.edit_model.insert(0, "gemini-test-switch")
        dialog._on_model_text_changed()
        dialog.edit_project.delete(0, "end")
        dialog.edit_project.insert(0, "my-test-proj-switch")
        dialog._on_project_text_changed()

        # ADC認証を開始 (target_profile_id として new_prof_id がキャプチャされる)
        fake_cli = r"C:\bin\gcloud.cmd"
        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("subprocess.Popen") as mock_popen, \
             patch.object(dialog, "_on_adc_command_completed") as mock_completed:
            mock_proc = MagicMock()
            mock_proc.wait.return_value = 0
            mock_popen.return_value = mock_proc

            dialog._on_launch_adc_clicked()
            mock_completed.assert_called_once_with("LOGIN", 0, new_prof_id)

        # ADC実行中にユーザーが UI 上で index 0 (TESTプロファイル) に切り替えた
        dialog.current_profile_index = 0

        # ADC完了コールバック実行 (target_profile_id は new_prof_id)
        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id=new_prof_id)

        # 最新の選択状態(index 0, TEST)が勝手に巻き戻されていないこと
        self.assertEqual(dialog.current_profile_index, 0)
        self.assertEqual(dialog.combo_env.get(), "テスト環境 (実験・プロンプト検証)")

        # 新規プロファイル (index 2) の内容がメモリ上で損なわれていないこと
        self.assertEqual(dialog.profiles[2]["environment"], "PRODUCTION")
        self.assertEqual(dialog.profiles[2]["model"], "gemini-test-switch")
        self.assertEqual(dialog.profiles[2]["project_id"], "my-test-proj-switch")
        self.assertEqual(dialog.profiles[2]["api_verification_status"], "unverified")

        # 対象外の index 0 プロファイルの認証状態が破壊されていないこと
        self.assertEqual(dialog.profiles[0]["api_verification_status"], "verified")

    def test_a04_18_unsaved_new_profile_not_persisted_to_disk_on_adc_completion(self):
        """18. 未保存の新規プロファイルに対するADC完了時に、profiles.dat へ勝手に書き込まれないこと"""
        dialog = self._create_dialog()

        # 新規追加し、PRODUCTION設定および入力
        dialog.add_profile()
        new_prof_id = dialog.profiles[2]["id"]
        dialog._on_env_changed("本番環境 (Vertex AI 国内限定)")
        dialog.edit_model.delete(0, "end")
        dialog.edit_model.insert(0, "gemini-test-unsaved-disk")
        dialog._on_model_text_changed()
        dialog.edit_project.delete(0, "end")
        dialog.edit_project.insert(0, "proj-unsaved-disk")
        dialog._on_project_text_changed()

        # ADC完了コールバック
        dialog._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id=new_prof_id)

        # ディスクから profiles.dat を読み出し
        disk_profiles = self.config_manager.load_profiles()
        self.assertEqual(len(disk_profiles), 2, "ディスク上のプロファイル件数は2件のままであること")
        self.assertNotIn(new_prof_id, [p["id"] for p in disk_profiles], "新規プロファイルがディスクに存在しないこと")
        # 元の初期プロファイル内容が改変されていないこと
        self.assertEqual(disk_profiles[0]["id"], "test_prof_1")
        self.assertEqual(disk_profiles[1]["id"], "prod_prof_1")
        self.assertEqual(disk_profiles[1]["project_id"], "original-gcp-project")

    def test_a04_19_explicit_save_and_cancel_behavior_for_new_profile(self):
        """19. 新規プロファイルのADC完了後の明示的保存(_commit_storage)とキャンセル(on_cancel_and_close)の検証"""
        # 5-1: 明示的保存 (_commit_storage)
        dialog1 = self._create_dialog()
        dialog1.add_profile()
        new_prof_id = dialog1.profiles[2]["id"]
        dialog1._on_env_changed("本番環境 (Vertex AI 国内限定)")
        dialog1.edit_model.delete(0, "end")
        dialog1.edit_model.insert(0, "gemini-test-explicit")
        dialog1._on_model_text_changed()
        dialog1.edit_project.delete(0, "end")
        dialog1.edit_project.insert(0, "proj-explicit")
        dialog1._on_project_text_changed()

        dialog1._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id=new_prof_id)

        # 明示的な保存を実行
        with patch("profile_dialog_ctk.messagebox.showinfo"):
            dialog1._commit_storage()

        saved = self.config_manager.load_profiles()
        self.assertEqual(len(saved), 3, "明示的保存後は3件に増加すること")
        new_saved = next(p for p in saved if p["id"] == new_prof_id)
        self.assertEqual(new_saved["environment"], "PRODUCTION")
        self.assertEqual(new_saved["model"], "gemini-test-explicit")
        self.assertEqual(new_saved["project_id"], "proj-explicit")
        self.assertEqual(new_saved["provider"], "vertex_ai")
        self.assertEqual(new_saved["auth_type"], "adc")

        # 5-2: キャンセル (on_cancel_and_close)
        # 状態をリセット
        self.config_manager.save_profiles(self.initial_profiles)
        dialog2 = self._create_dialog()
        dialog2.add_profile()
        new_prof_id2 = dialog2.profiles[2]["id"]
        dialog2._on_env_changed("本番環境 (Vertex AI 国内限定)")
        dialog2.edit_model.delete(0, "end")
        dialog2.edit_model.insert(0, "gemini-test-cancelled")
        dialog2._on_model_text_changed()
        dialog2.edit_project.delete(0, "end")
        dialog2.edit_project.insert(0, "proj-cancelled")
        dialog2._on_project_text_changed()

        dialog2._on_adc_command_completed("LOGIN", exit_code=0, target_profile_id=new_prof_id2)

        # キャンセル実行
        with patch("ctk_messagebox.ask_yes_no", return_value=True):
            dialog2.on_cancel_and_close()

        saved_after_cancel = self.config_manager.load_profiles()
        self.assertEqual(len(saved_after_cancel), 2, "キャンセル後はディスクは2件のままであること")
        self.assertNotIn(new_prof_id2, [p["id"] for p in saved_after_cancel], "キャンセルされたプロファイルはディスクに保存されないこと")




class TestIssueC19ProfileDeletionAndSaveSafety(unittest.TestCase):
    """
    ISSUE-C19: プロファイル削除・設定保存処理の安全性改善
    認証情報の喪失防止、アクティブプロファイル削除時の全非アクティブ化、
    Fail-Closed検査、Keyring登録/保存/削除の安全シーケンス等の徹底検証
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog_mock(self, profiles=None):
        from app_logger import setup_logger
        from profile_dialog_ctk import ProfileSettingsDialog

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}
        dialog.on_profile_activated = None
        dialog.logger = setup_logger()
        dialog.current_profile_index = 0

        if profiles is None:
            dialog.profiles = [
                {
                    "id": "p_prod",
                    "name": "本番環境 - Vertex AI",
                    "environment": "PRODUCTION",
                    "provider": "vertex_ai",
                    "model": "gemini-3.5-flash",
                    "region": "asia-northeast1",
                    "auth_type": "adc",
                    "credential_ref": "",
                    "project_id": "prod-proj",
                    "is_active": True,
                    "api_verification_status": "unset",
                },
                {
                    "id": "p_test",
                    "name": "TEST - AI Studio",
                    "environment": "TEST",
                    "provider": "google_ai_studio",
                    "model": "gemini-3.5-flash-lite",
                    "region": "",
                    "auth_type": "api_key",
                    "credential_ref": "cred_test_123",
                    "project_id": "",
                    "is_active": False,
                    "api_verification_status": "unset",
                },
            ]
        else:
            dialog.profiles = copy.deepcopy(profiles)

        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)

        # Mock widgets
        dialog.edit_name = MagicMock()
        dialog.combo_env = MagicMock()
        dialog.combo_provider = MagicMock()
        dialog.edit_model = MagicMock()
        dialog.combo_region = MagicMock()
        dialog.edit_project = MagicMock()
        dialog.edit_apikey = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog.btn_activate = MagicMock()
        dialog.btn_delete = MagicMock()
        dialog.btn_clone = MagicMock()
        dialog.btn_conn_test = MagicMock()
        dialog.profile_listbox = MagicMock()

        dialog._update_activate_button_state = MagicMock()
        dialog._load_profile_into_form = MagicMock()
        dialog._get_selected_index = MagicMock(return_value=0)
        dialog._get_status_color = MagicMock(return_value="#212121")
        dialog._sync_form_into_current_profile = MagicMock()
        dialog.config_manager = MagicMock()

        return dialog

    def test_c19_01_active_profile_deletion_makes_remaining_inactive(self):
        """1. アクティブプロファイル削除時、残存プロファイルが自動アクティブ化されず全て非アクティブになること"""
        dialog = self._create_dialog_mock()
        # p_prod (index 0) は is_active=True, p_test (index 1) は is_active=False
        dialog._get_selected_index.return_value = 0

        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=True):
            dialog.delete_profile()

        # 残存プロファイルは1件 (p_test)
        self.assertEqual(len(dialog.profiles), 1)
        self.assertEqual(dialog.profiles[0]["id"], "p_test")
        self.assertFalse(dialog.profiles[0]["is_active"], "残存プロファイルが自動アクティブ化されず非アクティブであること")

    def test_c19_02_delete_all_profiles_saves_empty_list(self):
        """2. 全プロファイル削除時、空リスト [] として正常に保存され、on_profile_activated(None) が通知されること"""
        dialog = self._create_dialog_mock(profiles=[
            {
                "id": "p_single",
                "name": "Single Profile",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_single",
                "project_id": "",
                "is_active": True,
            }
        ])
        dialog._get_selected_index.return_value = 0

        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=True):
            dialog.delete_profile()

        self.assertEqual(len(dialog.profiles), 0)
        mock_activated = MagicMock()
        dialog.on_profile_activated = mock_activated

        with patch("keyring.delete_password"):
            dialog._commit_storage()

        dialog.config_manager.save_profiles.assert_called_once_with([])
        mock_activated.assert_called_once_with(None)

    def test_c19_03_multiple_active_profiles_rejected_by_commit_storage(self):
        """3. 複数アクティブプロファイル (>=2) の不正状態が _commit_storage() で拒絶されること (Fail-Closed)"""
        dialog = self._create_dialog_mock()
        dialog.profiles[0]["is_active"] = True
        dialog.profiles[1]["is_active"] = True  # 2件ともアクティブ

        with self.assertRaises(ValueError) as ctx:
            dialog._commit_storage()

        self.assertIn("アクティブなプロファイルが複数存在します", str(ctx.exception))
        dialog.config_manager.save_profiles.assert_not_called()

    def test_c19_04_zero_active_profiles_saves_successfully_as_unconfigured(self):
        """4. 0件アクティブ（全プロファイル非アクティブ）が保存可能で UNCONFIGURED (None) として通知されること"""
        dialog = self._create_dialog_mock()
        dialog.profiles[0]["is_active"] = False
        dialog.profiles[1]["is_active"] = False

        mock_activated = MagicMock()
        dialog.on_profile_activated = mock_activated

        dialog._commit_storage()

        dialog.config_manager.save_profiles.assert_called_once()
        mock_activated.assert_called_once_with(None)

    def test_c19_05_on_profile_activated_none_transitions_main_to_unconfigured(self):
        """5. main._on_profile_activated(None) が例外なく UNCONFIGURED 状態へ遷移すること"""
        from main import MeSAPrototypeApp

        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.logger = MagicMock()
        app.update_header = MagicMock()
        app.refresh_records_list = MagicMock()
        app.set_status = MagicMock()
        app.current_env = "PRODUCTION"

        app._on_profile_activated(None)

        self.assertEqual(app.current_env, "UNCONFIGURED")
        app.update_header.assert_called_once_with(None)
        app.refresh_records_list.assert_called_once()

    def test_c19_06_zero_profiles_clears_form_and_disables_buttons(self):
        """6. プロファイル0件時、入力欄がクリアされ操作ボタンが無効化 (disabled) されること"""
        dialog = self._create_dialog_mock(profiles=[])
        dialog._refresh_profile_list()

        dialog.edit_name.delete.assert_called_with(0, "end")
        dialog.edit_model.delete.assert_called_with(0, "end")
        dialog.edit_project.delete.assert_called_with(0, "end")
        dialog.edit_apikey.delete.assert_called_with(0, "end")
        dialog.btn_activate.configure.assert_called_with(state="disabled")
        dialog.btn_delete.configure.assert_called_with(state="disabled")
        dialog.btn_clone.configure.assert_called_with(state="disabled")
        dialog.btn_conn_test.configure.assert_called_with(state="disabled")

    def test_c19_07_save_failure_does_not_delete_existing_keyring_credentials(self):
        """7. 設定ファイル保存失敗 (save_profiles 例外) 時に既存Keyring資格情報が削除されないこと"""
        from app_paths import get_keyring_service_name

        dialog = self._create_dialog_mock()
        dialog.pending_delete_credentials.add("cred_del_target")
        dialog.config_manager.save_profiles.side_effect = IOError("Disk full or permission denied")

        with patch("keyring.delete_password") as mock_del:
            with self.assertRaises(IOError):
                dialog._commit_storage()

            # 保存失敗のため削除キューは一切適用されないこと
            mock_del.assert_not_called()

    def test_c19_08_keyring_registration_failure_aborts_save_and_does_not_save_config(self):
        """8. Keyring登録失敗時に設定ファイル保存が中止され、profiles.dat が更新されないこと"""
        dialog = self._create_dialog_mock()
        dialog.pending_api_keys["cred_test_123"] = "AIzaSyNewKey123"

        with patch("keyring.set_password", side_effect=Exception("Keyring service unavailable")):
            with self.assertRaises(Exception):
                dialog._commit_storage()

            dialog.config_manager.save_profiles.assert_not_called()

    def test_c19_09_multiple_keyring_registration_partial_failure_rolls_back(self):
        """9. 複数プロファイルのKeyring登録で途中失敗した場合、先行登録分がロールバック削除されること"""
        from app_paths import get_keyring_service_name

        p1 = {
            "id": "p1",
            "name": "P1",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_p1",
            "project_id": "",
            "is_active": True,
        }
        p2 = {
            "id": "p2",
            "name": "P2",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_p2",
            "project_id": "",
            "is_active": False,
        }
        dialog = self._create_dialog_mock(profiles=[p1, p2])
        dialog.pending_api_keys["cred_p1"] = "key1"
        dialog.pending_api_keys["cred_p2"] = "key2"

        call_count = [0]
        def set_pw_side_effect(service, ref, key):
            call_count[0] += 1
            if call_count[0] == 2:
                raise Exception("Simulated Keyring Failure on 2nd key")

        deleted_refs = []
        def del_pw_side_effect(service, ref):
            deleted_refs.append(ref)

        with patch("keyring.set_password", side_effect=set_pw_side_effect):
            with patch("keyring.delete_password", side_effect=del_pw_side_effect):
                with self.assertRaises(Exception):
                    dialog._commit_storage()

        # 1件目の新refがロールバック削除されたことを確認
        self.assertEqual(len(deleted_refs), 1)
        dialog.config_manager.save_profiles.assert_not_called()

    def test_c19_10_new_key_registered_then_config_save_fails_rolls_back_new_key(self):
        """10. 新キー登録成功後に設定ファイル保存が失敗した場合、新キーがロールバック削除され旧キーが保全されること"""
        from app_paths import get_keyring_service_name

        dialog = self._create_dialog_mock()
        dialog.pending_api_keys["cred_test_123"] = "AIzaSyBrandNewKey"
        dialog.config_manager.save_profiles.side_effect = IOError("Simulated disk error")

        deleted_refs = []
        def del_pw_side_effect(service, ref):
            deleted_refs.append(ref)

        with patch("keyring.set_password"):
            with patch("keyring.delete_password", side_effect=del_pw_side_effect):
                with self.assertRaises(IOError):
                    dialog._commit_storage()

        # 新しく採番された ref のみがロールバック削除され、旧 cred_test_123 は削除されないこと
        self.assertEqual(len(deleted_refs), 1)
        self.assertNotEqual(deleted_refs[0], "cred_test_123")
        # プロファイルの ref も元の cred_test_123 に戻っていること
        self.assertEqual(dialog.profiles[1]["credential_ref"], "cred_test_123")

    def test_c19_11_rollback_cleanup_failure_does_not_corrupt_existing_keys(self):
        """11. ロールバック中のクリーンアップ削除失敗時も例外ハンドラが機能し旧refが復元されること"""
        dialog = self._create_dialog_mock()
        dialog.pending_api_keys["cred_test_123"] = "AIzaSyBrandNewKey"
        dialog.config_manager.save_profiles.side_effect = IOError("Simulated disk error")

        with patch("keyring.set_password"):
            with patch("keyring.delete_password", side_effect=Exception("Keyring deletion error during rollback")):
                with self.assertRaises(IOError):
                    dialog._commit_storage()

        # プロファイルの ref が元の cred_test_123 に安全に復帰していること
        self.assertEqual(dialog.profiles[1]["credential_ref"], "cred_test_123")

    def test_c19_12_shared_credential_ref_not_deleted_when_one_profile_deleted(self):
        """12. 複数プロファイルで同一の credential_ref を共有している場合、片方削除で資格情報が破棄されないこと"""
        from app_paths import get_keyring_service_name

        p1 = {
            "id": "p1",
            "name": "P1",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_shared_123",
            "project_id": "",
            "is_active": True,
        }
        p2 = {
            "id": "p2",
            "name": "P2",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_shared_123",
            "project_id": "",
            "is_active": False,
        }
        dialog = self._create_dialog_mock(profiles=[p1, p2])
        dialog._get_selected_index.return_value = 0

        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=True):
            dialog.delete_profile()

        # 共有されているため pending_delete_credentials に入らないこと
        self.assertNotIn("cred_shared_123", dialog.pending_delete_credentials)

        with patch("keyring.delete_password") as mock_del:
            dialog._commit_storage()
            mock_del.assert_not_called()

    def test_c19_13_keyring_deletion_failure_post_save_does_not_invalidate_config(self):
        """13. 保存成功後の不要資格情報削除失敗時、保存済み設定が破棄されずアクティブ状態が維持されること"""
        dialog = self._create_dialog_mock()
        dialog.pending_delete_credentials.add("cred_obsolete")

        mock_activated = MagicMock()
        dialog.on_profile_activated = mock_activated

        with patch("keyring.delete_password", side_effect=Exception("Keyring delete locked")):
            # 例外が外へ漏れず正常終了すること
            dialog._commit_storage()

        dialog.config_manager.save_profiles.assert_called_once()
        mock_activated.assert_called_once_with(dialog.profiles[0])

    def test_c19_14_keyring_deletion_failure_logged_as_warning(self):
        """14. 保存成功後の不要資格情報削除失敗時、サイレントに成功扱いとせず warning ログが記録されること"""
        dialog = self._create_dialog_mock()
        dialog.pending_delete_credentials.add("cred_obsolete_warn")

        with patch("keyring.delete_password", side_effect=Exception("Keyring permission denied")):
            with patch.object(dialog.logger, "warning") as mock_warn:
                dialog._commit_storage()
                mock_warn.assert_called()
                self.assertTrue(any("Keyring credential deletion warning" in str(c) for c in mock_warn.call_args_list))

    def test_c19_15_opening_profile_dialog_while_sending_is_blocked(self):
        """15. AI送信中 (is_sending=True) はAI接続設定画面の起動が抑止されること"""
        from main import MeSAPrototypeApp

        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.is_recording = False
        app.is_sending = True

        with patch("ctk_messagebox.show_warning") as mock_warn:
            app._on_open_profile_dialog()
            mock_warn.assert_called_once()
            self.assertIn("送信中の操作制限", mock_warn.call_args[0][0])




class TestDefaultModelUnification(unittest.TestCase):
    """
    TEST/PROD 新規プロファイルのデフォルトモデル一元管理・設定検証テストスイート
    """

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

    def test_01_new_test_profile_model_is_gemini_38_flash(self):
        """1. 新規TESTプロファイルのモデルが gemini-3.8-flash になること"""
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.profiles = []
        dialog.pending_api_keys = {}
        dialog._sync_form_into_current_profile = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog.add_profile()

        self.assertEqual(len(dialog.profiles), 1)
        new_prof = dialog.profiles[0]
        self.assertEqual(new_prof["environment"], "TEST")
        self.assertEqual(new_prof["model"], "gemini-3.8-flash")
        self.assertEqual(new_prof["model"], DEFAULT_TEST_MODEL)

    def test_02_new_production_profile_model_is_gemini_38_flash(self):
        """2. 新規PRODUCTIONプロファイルのモデルが gemini-3.8-flash になること"""
        profiles = self.cm.load_profiles()
        prod_prof = next(p for p in profiles if p["environment"] == "PRODUCTION")
        self.assertEqual(prod_prof["model"], "gemini-3.8-flash")
        self.assertEqual(prod_prof["model"], DEFAULT_PRODUCTION_MODEL)

    def test_03_independent_constants_and_helper(self):
        """3. TESTとPRODUCTIONのデフォルト値がそれぞれ独立した定数から取得されること"""
        self.assertEqual(DEFAULT_TEST_MODEL, "gemini-3.8-flash")
        self.assertEqual(DEFAULT_PRODUCTION_MODEL, "gemini-3.8-flash")
        self.assertEqual(get_default_model_for_env("TEST"), DEFAULT_TEST_MODEL)
        self.assertEqual(get_default_model_for_env("PRODUCTION"), DEFAULT_PRODUCTION_MODEL)

    def test_04_existing_test_profile_retains_saved_model(self):
        """4. 既存TESTプロファイルを読み込んでも保存済みのモデル名が維持されること"""
        custom_profiles = [
            {
                "id": "test_cust_1",
                "name": "Legacy TEST",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_cust_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        self.cm.save_profiles(custom_profiles)

        reloaded = self.cm.load_profiles()
        self.assertEqual(reloaded[0]["model"], "gemini-2.5-flash")

    def test_05_existing_production_profile_retains_saved_model(self):
        """5. 既存PRODUCTIONプロファイルを読み込んでも保存済みのモデル名が維持されること"""
        custom_profiles = [
            {
                "id": "prod_cust_1",
                "name": "Legacy PROD",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-1.5-pro",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "my-project",
                "is_active": False,
                "api_verification_status": "verified",
            }
        ]
        self.cm.save_profiles(custom_profiles)

        reloaded = self.cm.load_profiles()
        self.assertEqual(reloaded[0]["model"], "gemini-1.5-pro")

    def test_06_edited_model_retained_on_save(self):
        """6. 既存プロファイルを編集して別のモデルを保存した場合、そのモデル名が維持されること"""
        profiles = self.cm.load_profiles()
        profiles[0]["model"] = "gemini-1.5-flash-8b"
        self.cm.save_profiles(profiles)

        reloaded = self.cm.load_profiles()
        self.assertEqual(reloaded[0]["model"], "gemini-1.5-flash-8b")

    def test_07_cloned_profile_inherits_source_model(self):
        """7. プロファイル複製時に複製元のモデル名が引き継がれること（デフォルトモデルで上書きされない）"""
        source_profile = {
            "id": "src_001",
            "name": "Source Custom",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-2.0-flash-exp",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_src_001",
            "project_id": "",
            "is_active": True,
            "api_verification_status": "verified",
        }
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.profiles = [source_profile]
        dialog.pending_api_keys = {}
        dialog._sync_form_into_current_profile = MagicMock()
        dialog._get_selected_index = MagicMock(return_value=0)
        dialog._refresh_profile_list = MagicMock()

        dialog.clone_profile()
        self.assertEqual(len(dialog.profiles), 2)
        cloned = dialog.profiles[1]
        self.assertEqual(cloned["model"], "gemini-2.0-flash-exp")
        self.assertEqual(cloned["name"], "Source Custom のコピー")

    def test_08_all_new_creation_paths_use_constants(self):
        """8. 初回起動・B01-R再作成・GUIフォールバックなど、すべての新規作成経路で同じ定数が利用されること"""
        # 経路A: 初回起動 _initialize_defaults
        cm_new = ConfigManager()
        p_init = cm_new.load_profiles()
        self.assertEqual(p_init[0]["model"], DEFAULT_TEST_MODEL)
        self.assertEqual(p_init[1]["model"], DEFAULT_PRODUCTION_MODEL)

        # 経路B: B01-R recreate_profiles_file
        with open(cm_new.profiles_path, "wb") as f:
            f.write(b"CORRUPT_BYTES")
        cm_new.load_profiles_with_status()
        recreated, _ = cm_new.recreate_profiles_with_verified_backup()
        self.assertEqual(recreated[0]["model"], DEFAULT_TEST_MODEL)
        self.assertEqual(recreated[1]["model"], DEFAULT_PRODUCTION_MODEL)

        # 経路C: GUI fallback _create_default_profile_list
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog._create_default_profile_list()
        self.assertEqual(dialog.profiles[0]["model"], DEFAULT_TEST_MODEL)
        self.assertEqual(dialog.profiles[1]["model"], DEFAULT_PRODUCTION_MODEL)

    def test_09_unconfigured_or_unknown_env_rejected_by_helper(self):
        """9. 不明な環境や UNCONFIGURED を誤って TEST または PRODUCTION のデフォルトに割り当てないこと"""
        for invalid_env in ["UNCONFIGURED", "UNKNOWN", "", None, "DEV", 123]:
            with self.assertRaises(ValueError):
                get_default_model_for_env(invalid_env)




class TestGuiEnvironmentSwitchModelBehavior(unittest.TestCase):
    """
    MeSA デフォルトモデル一元化：GUI環境切替・プロバイダ変更・フォーム同期時の
    モデル名整合性および手動入力保護の検証テストスイート
    """

    def setUp(self):
        self.dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        self.dialog.profiles = []
        self.dialog.current_profile_index = 0
        self.dialog.pending_api_keys = {}
        self.dialog.pending_delete_credentials = set()
        self.dialog._get_selected_index = MagicMock(return_value=0)
        self.dialog._refresh_profile_list = MagicMock()
        self.dialog._update_status_display_for_current = MagicMock()
        self.dialog._update_activate_button_state = MagicMock()
        self.dialog._get_current_region_code = MagicMock(return_value="asia-northeast1")

        # Mock widgets
        self.dialog.combo_env = MagicMock()
        self.dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"
        self.dialog.combo_provider = MagicMock()
        self.dialog.combo_provider.get.return_value = "Google AI Studio"
        self.dialog.combo_region = MagicMock()
        self.dialog.lbl_provider_fixed = MagicMock()
        self.dialog.lbl_region_title = MagicMock()
        self.dialog.lbl_auth_type = MagicMock()
        self.dialog.lbl_adc_action_title = MagicMock()
        self.dialog.adc_action_frame = MagicMock()
        self.dialog.lbl_project_title = MagicMock()
        self.dialog.project_frame = MagicMock()
        self.dialog.lbl_apikey_title = MagicMock()
        self.dialog.edit_apikey = MagicMock()
        self.dialog.edit_apikey.get.return_value = ""
        self.dialog.edit_name = MagicMock()
        self.dialog.edit_name.get.return_value = "テストプロファイル"
        self.dialog.edit_project = MagicMock()
        self.dialog.edit_project.get.return_value = ""

        self.model_val = ""
        self.dialog.edit_model = MagicMock()
        self.dialog.edit_model.get.side_effect = lambda: self.model_val
        def _delete(s, e):
            self.model_val = ""
        def _insert(idx, t):
            self.model_val = t
        self.dialog.edit_model.delete.side_effect = _delete
        self.dialog.edit_model.insert.side_effect = _insert

    def test_01_switch_new_test_profile_to_production_applies_prod_default(self):
        """1. 新規TESTプロファイルを作成し、PRODUCTIONに環境変更した場合、PRODUCTION用デフォルトモデルが適用される"""
        # TESTプロファイル（初期値: DEFAULT_TEST_MODEL）
        self.dialog.profiles = [{
            "id": "p_test_1",
            "name": "新規プロファイル",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": DEFAULT_TEST_MODEL,
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_1",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }]
        self.model_val = DEFAULT_TEST_MODEL

        # 本番環境へ切り替え (reset_region=True)
        self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"
        self.dialog._on_env_changed("本番環境 (Vertex AI・国内限定)", reset_region=True)

        self.assertEqual(self.model_val, DEFAULT_PRODUCTION_MODEL)
        self.assertEqual(self.dialog.profiles[0]["model"], DEFAULT_PRODUCTION_MODEL)
        self.assertEqual(self.dialog.profiles[0]["environment"], "PRODUCTION")

        # 将来 TEST と PRODUCTION で異なるモデル名が設定された場合の動的検証
        with patch("profile_dialog_ctk.get_default_model_for_env", side_effect=lambda env: "gemini-3.5-flash-lite" if env == "TEST" else "gemini-3.5-pro"):
            self.dialog.profiles[0]["environment"] = "TEST"
            self.dialog.profiles[0]["model"] = "gemini-3.5-flash-lite"
            self.model_val = "gemini-3.5-flash-lite"
            self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"

            self.dialog._on_env_changed("本番環境 (Vertex AI・国内限定)", reset_region=True)
            self.assertEqual(self.model_val, "gemini-3.5-pro")
            self.assertEqual(self.dialog.profiles[0]["model"], "gemini-3.5-pro")

    def test_02_empty_model_in_test_env_applies_test_default(self):
        """2. TEST環境でモデル欄が空になった場合、TEST用デフォルトモデルが適用される"""
        self.dialog.profiles = [{
            "id": "p_test_1",
            "name": "TEST",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_1",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }]
        self.dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"
        self.model_val = ""

        # プロバイダ変更時
        self.dialog._on_provider_changed("Google AI Studio")
        self.assertEqual(self.model_val, DEFAULT_TEST_MODEL)

        # フォーム同期時
        self.model_val = ""
        self.dialog._sync_form_into_current_profile()
        self.assertEqual(self.dialog.profiles[0]["model"], DEFAULT_TEST_MODEL)
        self.assertEqual(self.model_val, DEFAULT_TEST_MODEL)

    def test_03_empty_model_in_prod_env_applies_prod_default(self):
        """3. PRODUCTION環境でモデル欄が空になった場合、PRODUCTION用デフォルトモデルが適用される"""
        self.dialog.profiles = [{
            "id": "p_prod_1",
            "name": "PROD",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "credential_ref": "",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }]
        self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"
        self.model_val = ""

        # 環境切替時 (空欄)
        self.dialog._on_env_changed("本番環境 (Vertex AI・国内限定)", reset_region=True)
        self.assertEqual(self.model_val, DEFAULT_PRODUCTION_MODEL)

        # フォーム同期時 (空欄)
        self.model_val = ""
        self.dialog._sync_form_into_current_profile()
        self.assertEqual(self.dialog.profiles[0]["model"], DEFAULT_PRODUCTION_MODEL)
        self.assertEqual(self.model_val, DEFAULT_PRODUCTION_MODEL)

    def test_04_provider_change_in_test_and_prod_uses_respective_defaults(self):
        """4. TEST/PRODUCTIONのプロバイダ変更時に、各環境のデフォルトが使用される"""
        # TEST環境
        self.dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"
        self.model_val = ""
        self.dialog._on_provider_changed("Google AI Studio")
        self.assertEqual(self.model_val, DEFAULT_TEST_MODEL)

        self.model_val = ""
        self.dialog._on_provider_changed("Vertex AI")
        self.assertEqual(self.model_val, DEFAULT_TEST_MODEL)

        # PRODUCTION環境
        self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"
        self.model_val = ""
        self.dialog._on_provider_changed("Vertex AI")
        self.assertEqual(self.model_val, DEFAULT_PRODUCTION_MODEL)

    def test_05_custom_model_preserved_on_env_change(self):
        """5. ユーザーが独自モデル名を入力した状態で環境変更しても、意図せず上書きされない"""
        # TEST -> PROD で独自モデルが維持されること
        self.dialog.profiles = [{
            "id": "p_test_1",
            "name": "TEST Custom",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "my-custom-model-v1",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_1",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }]
        self.model_val = "my-custom-model-v1"
        self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"
        self.dialog._on_env_changed("本番環境 (Vertex AI・国内限定)", reset_region=True)

        self.assertEqual(self.model_val, "my-custom-model-v1")
        self.assertEqual(self.dialog.profiles[0]["model"], "my-custom-model-v1")

        # PROD -> TEST で独自モデルが維持されること
        self.dialog.profiles[0]["environment"] = "PRODUCTION"
        self.dialog.profiles[0]["model"] = "special-enterprise-model"
        self.model_val = "special-enterprise-model"
        self.dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"
        self.dialog._on_env_changed("テスト環境 (実験・プロンプト検証)", reset_region=True)

        self.assertEqual(self.model_val, "special-enterprise-model")
        self.assertEqual(self.dialog.profiles[0]["model"], "special-enterprise-model")

    def test_06_existing_saved_model_not_altered_on_load_or_sync(self):
        """6. 既存プロファイルの保存済みモデル名が、単なるダイアログ表示やフォーム同期によって変更されない"""
        saved_profile = {
            "id": "p_saved_1",
            "name": "Saved Profile",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "gemini-1.5-pro",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "credential_ref": "",
            "project_id": "proj-123",
            "is_active": True,
            "api_verification_status": "verified",
        }
        self.dialog.profiles = [saved_profile]

        # フォームロード時の _on_env_changed(reset_region=False)
        self.model_val = "gemini-1.5-pro"
        self.dialog.combo_env.get.return_value = "本番環境 (Vertex AI・国内限定)"
        self.dialog._on_env_changed("本番環境 (Vertex AI・国内限定)", reset_region=False)

        self.assertEqual(self.model_val, "gemini-1.5-pro")
        self.assertEqual(self.dialog.profiles[0]["model"], "gemini-1.5-pro")

        # 同期実行
        self.dialog._sync_form_into_current_profile()
        self.assertEqual(self.model_val, "gemini-1.5-pro")
        self.assertEqual(self.dialog.profiles[0]["model"], "gemini-1.5-pro")

    def test_07_unconfigured_or_unknown_env_does_not_assign_default(self):
        """7. UNCONFIGURED や未知の環境では、デフォルトモデルを暗黙に割り当てない"""
        self.dialog.profiles = [{
            "id": "p_unconf",
            "name": "Unconfigured Profile",
            "environment": "UNCONFIGURED",
            "provider": "none",
            "model": "",
            "region": "",
            "auth_type": "none",
            "credential_ref": "",
            "project_id": "",
            "is_active": False,
            "api_verification_status": "unset",
        }]
        self.dialog.combo_env.get.return_value = "UNCONFIGURED"
        self.model_val = ""

        self.dialog._sync_form_into_current_profile()
        self.assertEqual(self.dialog.profiles[0]["model"], "")
        self.assertEqual(self.model_val, "")

    def test_08_clone_profile_preserves_model(self):
        """8. プロファイル複製時のモデル引き継ぎに影響がない"""
        source = {
            "id": "p_source",
            "name": "Source",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "gemini-ultra-custom",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "credential_ref": "cred_src",
            "project_id": "proj-src",
            "is_active": True,
            "api_verification_status": "verified",
        }
        self.dialog.profiles = [source]
        self.dialog._sync_form_into_current_profile = MagicMock()
        self.dialog._get_selected_index = MagicMock(return_value=0)
        self.dialog.clone_profile()

        self.assertEqual(len(self.dialog.profiles), 2)
        cloned = self.dialog.profiles[1]
        self.assertEqual(cloned["model"], "gemini-ultra-custom")


class TestIssueB_ApiKeyPlaceholderDisplay(unittest.TestCase):
    """課題B: APIキー入力欄プレースホルダー表示改善のユニットテスト"""

    @classmethod
    def setUpClass(cls):
        import customtkinter as ctk
        cls.ctk = ctk
        cls.root = ctk.CTk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.config_manager = ConfigManager()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog_with_entry(self, profiles, initial_idx=0):
        import customtkinter as ctk
        from profile_dialog_ctk import ProfileSettingsDialog
        from app_logger import setup_logger

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog.config_manager = self.config_manager
        dialog.profiles = copy.deepcopy(profiles)
        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)
        dialog.current_profile_index = initial_idx
        dialog._get_selected_index = MagicMock(side_effect=lambda: dialog.current_profile_index)
        dialog.pending_api_keys = {}
        dialog.pending_delete_credentials = set()
        dialog.on_profile_activated = None

        dialog.edit_name = ctk.CTkEntry(self.root)
        dialog.edit_model = ctk.CTkEntry(self.root)
        dialog.edit_project = ctk.CTkEntry(self.root)
        dialog.edit_apikey = ctk.CTkEntry(
            self.root,
            show="*",
            placeholder_text="APIキーを入力してください"
        )
        dialog.combo_env = MagicMock()
        dialog.combo_env.get.return_value = "テスト環境 (実験・プロンプト検証)"
        dialog.combo_region = MagicMock()
        dialog.combo_provider = MagicMock()
        dialog.combo_provider.get.return_value = "Google AI Studio"
        dialog.lbl_api_status = MagicMock()
        dialog._draw_api_status_dot = MagicMock()
        dialog.profile_listbox = MagicMock()
        dialog.btn_toggle_project = MagicMock()
        dialog.lbl_provider_fixed = MagicMock()
        dialog.lbl_region_title = MagicMock()
        dialog.lbl_auth_type = MagicMock()
        dialog.lbl_project_title = MagicMock()
        dialog.project_frame = MagicMock()
        dialog.lbl_apikey_title = MagicMock()
        dialog.lbl_adc_action_title = MagicMock()
        dialog.adc_action_frame = MagicMock()
        dialog._update_activate_button_state = MagicMock()
        dialog.btn_activate = MagicMock()

        dialog._load_profile_into_form(initial_idx)
        return dialog

    def test_b01_initial_display_registered_apikey_shows_placeholder(self):
        """1. APIキー登録済みプロファイルで、ダイアログ初期表示時にプレースホルダーが表示される"""
        profiles = [
            {
                "id": "test_reg_1",
                "name": "TEST AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_test_reg_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        with patch("keyring.get_password", return_value="ai_studio_secret_key_123"):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            # CTkEntryの公開API get() は空文字を返す（プレースホルダー活性時）
            self.assertEqual(dialog.edit_apikey.get(), "")
            # 実際の Tkinter Entry に指定のプレースホルダーが描画されていること
            self.assertEqual(dialog.edit_apikey._entry.get(), "[登録済] 変更時のみ入力")
            self.assertTrue(dialog.edit_apikey._placeholder_text_active)

    def test_b02_switch_to_registered_profile_shows_placeholder(self):
        """2. 別プロファイルからAPIキー登録済みプロファイルへ切り替えた場合も表示される"""
        profiles = [
            {
                "id": "prod_1",
                "name": "PROD Profile",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "proj-vertex",
                "is_active": True,
                "api_verification_status": "verified",
            },
            {
                "id": "test_reg_2",
                "name": "TEST Profile Registered",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_test_reg_2",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "verified",
            }
        ]
        with patch("keyring.get_password", return_value="ai_studio_secret_key_456"):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            # プロファイル1に切り替え
            dialog._load_profile_into_form(1)
            self.assertEqual(dialog.edit_apikey.get(), "")
            self.assertEqual(dialog.edit_apikey._entry.get(), "[登録済] 変更時のみ入力")
            self.assertTrue(dialog.edit_apikey._placeholder_text_active)

    def test_b03_unregistered_profile_shows_input_prompt_placeholder(self):
        """3. APIキー未登録プロファイルでは新規入力用プレースホルダーになる"""
        profiles = [
            {
                "id": "test_unreg_1",
                "name": "TEST Profile Unregistered",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_unreg_ref",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "unset",
            }
        ]
        with patch("keyring.get_password", return_value=None):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            self.assertEqual(dialog.edit_apikey.get(), "")
            self.assertEqual(dialog.edit_apikey._entry.get(), "APIキーを入力してください")
            self.assertTrue(dialog.edit_apikey._placeholder_text_active)

    def test_b04_secret_key_not_inserted_into_entry(self):
        """4. 保存済みAPIキーの実値が入力欄に挿入されていない"""
        secret_val = "SECRET_NEVER_REVEAL_PLAIN_TEXT"
        profiles = [
            {
                "id": "test_secret_check",
                "name": "TEST Secret",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_secret_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        with patch("keyring.get_password", return_value=secret_val):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            self.assertNotEqual(dialog.edit_apikey.get(), secret_val)
            self.assertNotEqual(dialog.edit_apikey._entry.get(), secret_val)

    def test_b05_masking_enabled(self):
        """5. 新規入力したAPIキーは従来どおりマスキングされる"""
        profiles = [
            {
                "id": "test_mask",
                "name": "TEST Mask",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_mask",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "unset",
            }
        ]
        with patch("keyring.get_password", return_value=None):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            self.assertEqual(dialog.edit_apikey._pre_placeholder_arguments.get("show"), "*")

    def test_b06_saving_without_input_preserves_existing_keyring_credential(self):
        """6. 入力せずにプロファイルを保存しても、既存のKeyring登録が維持される"""
        profiles = [
            {
                "id": "test_keep_cred",
                "name": "TEST Keep Credential",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_keep_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        with patch("keyring.get_password", return_value="persisted_key_123"):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            self.assertNotIn("cred_keep_1", dialog.pending_api_keys)
            self.assertNotIn("cred_keep_1", dialog.pending_delete_credentials)

    def test_b07_switching_profile_does_not_leak_pending_apikey(self):
        """7. プロファイル切り替え時にAPIキーの入力内容が別プロファイルへ混入しない"""
        profiles = [
            {
                "id": "prof_a",
                "name": "Profile A",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_a",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "unset",
            },
            {
                "id": "prof_b",
                "name": "Profile B",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "auth_type": "api_key",
                "credential_ref": "cred_b",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "verified",
            }
        ]
        with patch("keyring.get_password", return_value="secret_b_saved"):
            dialog = self._create_dialog_with_entry(profiles, initial_idx=0)
            dialog.pending_api_keys["cred_a"] = "new_key_typed_for_a"

            dialog._load_profile_into_form(1)
            self.assertEqual(dialog.edit_apikey.get(), "")
            self.assertEqual(dialog.edit_apikey._entry.get(), "[登録済] 変更時のみ入力")
            self.assertNotIn("cred_b", dialog.pending_api_keys)


class TestIssueA_ADCRevokeAllProdReset(unittest.TestCase):
    """課題A: ADC認証削除後の全PRODプロファイル接続状態リセットのユニットテスト"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        self.config_manager = ConfigManager()

        self.initial_profiles = [
            {
                "id": "prod_prof_1",
                "name": "PROD Tokyo",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "tokyo-proj",
                "is_active": True,
                "api_verification_status": "verified",
                "last_latency": "0.22秒",
            },
            {
                "id": "prod_prof_2",
                "name": "PROD Osaka",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "region": "asia-northeast2",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "osaka-proj",
                "is_active": False,
                "api_verification_status": "verified",
                "last_latency": "0.35秒",
            },
            {
                "id": "test_prof_1",
                "name": "TEST AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_test_1",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "verified",
                "last_latency": "0.15秒",
            },
        ]
        self.config_manager.save_profiles(self.initial_profiles)

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def _create_dialog(self, profiles=None):
        from profile_dialog_ctk import ProfileSettingsDialog
        from app_logger import setup_logger

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.logger = setup_logger()
        dialog._is_testing = False
        dialog._is_adc_running = False
        dialog.config_manager = self.config_manager
        dialog.profiles = copy.deepcopy(profiles or self.initial_profiles)
        dialog.initial_profiles_json = json.dumps(dialog.profiles, sort_keys=True)
        dialog.current_profile_index = 0
        dialog._get_selected_index = MagicMock(side_effect=lambda: dialog.current_profile_index)
        dialog.pending_api_keys = {}
        dialog.pending_delete_credentials = set()
        dialog.on_profile_activated = None
        dialog.btn_launch_adc = MagicMock()
        dialog.btn_revoke_adc = MagicMock()
        dialog.btn_conn_test = MagicMock()
        dialog.lbl_api_status = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._update_status_display_for_current = MagicMock()
        dialog._show_adc_info_dialog = MagicMock()
        dialog._show_adc_warning_dialog = MagicMock()
        return dialog

    def test_a01_revoke_success_resets_all_prod_profiles_to_unverified(self):
        """1. 複数PRODプロファイルがverifiedの場合、ADC削除成功後に全件unverifiedになり、last_latencyが削除される"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        self.assertEqual(dialog.profiles[0]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[0])

        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[1])

    def test_a02_revoke_leaves_test_profiles_untouched(self):
        """2. TESTプロファイルはverified等の元の状態およびlatencyを維持する"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        self.assertEqual(dialog.profiles[2]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[2]["last_latency"], "0.15秒")

    def test_a03_revoke_persists_to_disk_all_prod_unverified(self):
        """3. 保存後、再読み込みしても全PRODの状態がunverifiedであり、TESTは維持されている"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        saved = self.config_manager.load_profiles()
        p0 = next(p for p in saved if p["id"] == "prod_prof_1")
        p1 = next(p for p in saved if p["id"] == "prod_prof_2")
        p2 = next(p for p in saved if p["id"] == "test_prof_1")

        self.assertEqual(p0["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", p0)

        self.assertEqual(p1["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", p1)

        self.assertEqual(p2["api_verification_status"], "verified")
        self.assertEqual(p2["last_latency"], "0.15秒")

    def test_a04_non_active_prod_profile_also_reset(self):
        """4. 現在選択されていないPRODプロファイルも更新される"""
        dialog = self._create_dialog()
        dialog.current_profile_index = 0
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        self.assertEqual(dialog.profiles[1]["api_verification_status"], "unverified")
        self.assertNotIn("last_latency", dialog.profiles[1])

    def test_a05_cancel_confirmation_does_not_reset(self):
        """5. ADC削除の確認をキャンセルした場合、状態が変わらない"""
        dialog = self._create_dialog()
        fake_cli = r"C:\bin\gcloud.cmd"
        with patch.object(dialog, "_resolve_gcloud_cli", return_value=(fake_cli, "PATH")), \
             patch("profile_dialog_ctk.messagebox.askyesno", return_value=False), \
             patch.object(dialog, "_run_adc_command_async") as mock_run:
            dialog._on_revoke_adc_clicked()
            mock_run.assert_not_called()

        self.assertEqual(dialog.profiles[0]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[2]["api_verification_status"], "verified")

    def test_a06_failed_revoke_command_does_not_reset(self):
        """6. ADC削除コマンドが失敗した場合 (exit_code != 0)、状態が変わらない"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=1, target_profile_id="prod_prof_1")

        self.assertEqual(dialog.profiles[0]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[0]["last_latency"], "0.22秒")
        self.assertEqual(dialog.profiles[1]["api_verification_status"], "verified")
        self.assertEqual(dialog.profiles[1]["last_latency"], "0.35秒")

        saved = self.config_manager.load_profiles()
        self.assertEqual(saved[0]["api_verification_status"], "verified")
        self.assertEqual(saved[1]["api_verification_status"], "verified")
        dialog._show_adc_warning_dialog.assert_called_once()

    def test_a07_unsaved_form_edits_not_leaked_to_disk(self):
        """7. 未保存フォームの編集内容がディスクに混入しない (ISSUE-A04保護)"""
        dialog = self._create_dialog()
        dialog.profiles[0]["model"] = "gemini-new-unsaved-model"
        dialog.profiles[0]["project_id"] = "unsaved-proj-id"

        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        self.assertEqual(dialog.profiles[0]["api_verification_status"], "unverified")

        saved = self.config_manager.load_profiles()
        p0 = next(p for p in saved if p["id"] == "prod_prof_1")
        self.assertEqual(p0["model"], "gemini-2.5-flash")
        self.assertEqual(p0["project_id"], "tokyo-proj")
        self.assertEqual(p0["api_verification_status"], "unverified")

    def test_a08_fail_closed_on_corrupt_profiles_dat(self):
        """8. is_profiles_save_permitted()がFalseの場合、Fail-Closedが維持される"""
        dialog = self._create_dialog()
        with open(self.config_manager.profiles_path, "wb") as f:
            f.write(b"CORRUPTED_RAW_BYTES_NOT_JSON")

        self.config_manager._profiles_status = None
        self.config_manager.load_profiles_with_status()
        self.assertFalse(self.config_manager.is_profiles_save_permitted())

        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        with open(self.config_manager.profiles_path, "rb") as f:
            content = f.read()
        self.assertEqual(content, b"CORRUPTED_RAW_BYTES_NOT_JSON")

        dialog._show_adc_warning_dialog.assert_called_once()
        args, _ = dialog._show_adc_warning_dialog.call_args
        self.assertIn("警告", args[0])

    def test_a09_gui_display_updated_for_all_prod(self):
        """9. ADC削除成功後のGUI表示更新 (リスト更新および選択行ステータス更新) が実行される"""
        dialog = self._create_dialog()
        dialog._on_adc_command_completed("REVOKE", exit_code=0, target_profile_id="prod_prof_1")

        dialog._refresh_profile_list.assert_called_once()
        dialog._update_status_display_for_current.assert_called_once()


if __name__ == "__main__":
    unittest.main()
