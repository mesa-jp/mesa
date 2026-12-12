"""
MeSA Phase E-4: Automated Unit & Integration Tests for ADC Authentication Pathway
Validates:
  - Strict priority order: GOOGLE_APPLICATION_CREDENTIALS -> CLOUDSDK_CONFIG -> APPDATA
  - Explicit enforcement of 'authorized_user' format and rejection of service_account, etc.
  - Preservation of quota_project_id, scopes, and credentials passing to genai.Client
  - Zero invocations of google.auth.default(), _cloud_sdk.get_project_id(), or gcloud.cmd subprocess
  - TEST environment (Google AI Studio / API key) absolute isolation and backward compatibility
  - Comprehensive abnormal case handling without silent fallback
"""

import os
import sys
import json
import tempfile
import unittest
import unittest.mock as mock

# Add repo root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_client import (
    AIClient,
    Profile,
    get_standard_adc_path,
    _load_authorized_user_credentials,
)
from google.oauth2 import credentials


class TestAIClientADCAuthentication(unittest.TestCase):
    def setUp(self):
        # Save environment variables to restore in tearDown
        self._orig_env = {
            "GOOGLE_APPLICATION_CREDENTIALS": os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"),
            "CLOUDSDK_CONFIG": os.environ.get("CLOUDSDK_CONFIG"),
            "APPDATA": os.environ.get("APPDATA"),
        }
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is not None:
                os.environ[k] = v
            elif k in os.environ:
                del os.environ[k]
        self.temp_dir.cleanup()

    def _create_mock_adc(self, data: dict, filename: str = "application_default_credentials.json") -> str:
        filepath = os.path.join(self.temp_dir.name, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return filepath

    # -------------------------------------------------------------------------
    # 1. 正常系テスト (Normal Cases)
    # -------------------------------------------------------------------------

    def test_01_search_priority_google_application_credentials(self):
        """GOOGLE_APPLICATION_CREDENTIALS が最優先されること"""
        custom_adc = self._create_mock_adc(
            {"type": "authorized_user", "client_id": "c1", "client_secret": "s1", "refresh_token": "r1"},
            filename="custom_adc.json"
        )
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = custom_adc
        os.environ["CLOUDSDK_CONFIG"] = r"C:\fake\cloudsdk"
        os.environ["APPDATA"] = r"C:\fake\appdata"

        path = get_standard_adc_path()
        self.assertEqual(path, custom_adc)

    def test_02_search_priority_cloudsdk_config(self):
        """GOOGLE_APPLICATION_CREDENTIALS が未設定で CLOUDSDK_CONFIG が設定されている場合のパス"""
        if "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
        os.environ["CLOUDSDK_CONFIG"] = r"C:\custom\cloudsdk"
        os.environ["APPDATA"] = r"C:\standard\appdata"

        path = get_standard_adc_path()
        expected = os.path.join(r"C:\custom\cloudsdk", "application_default_credentials.json")
        self.assertEqual(path, expected)

    def test_03_search_priority_appdata_standard(self):
        """標準Windows環境における %APPDATA%\\gcloud\\application_default_credentials.json の解決"""
        if "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
        if "CLOUDSDK_CONFIG" in os.environ:
            del os.environ["CLOUDSDK_CONFIG"]
        os.environ["APPDATA"] = r"C:\Users\Doctor\AppData\Roaming"

        path = get_standard_adc_path()
        expected = os.path.join(r"C:\Users\Doctor\AppData\Roaming", "gcloud", "application_default_credentials.json")
        self.assertEqual(path, expected)

    def test_04_credentials_from_authorized_user_info_and_quota_project_id(self):
        """authorized_user 形式から正常に Credentials が生成され、quota_project_id が保持されること"""
        adc_data = {
            "type": "authorized_user",
            "client_id": "mock_client_id_123.apps.googleusercontent.com",
            "client_secret": "mock_secret_xyz",
            "refresh_token": "mock_refresh_token_abc",
            "quota_project_id": "mesa-test-quota-project-999",
            "account": "doctor@clinic.example.com",
            "universe_domain": "googleapis.com"
        }
        mock_file = self._create_mock_adc(adc_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        creds = _load_authorized_user_credentials()
        self.assertIsInstance(creds, credentials.Credentials)
        self.assertEqual(creds.client_id, "mock_client_id_123.apps.googleusercontent.com")
        self.assertEqual(creds.client_secret, "mock_secret_xyz")
        self.assertEqual(creds.refresh_token, "mock_refresh_token_abc")
        self.assertEqual(creds.quota_project_id, "mesa-test-quota-project-999")
        self.assertEqual(creds.scopes, ["https://www.googleapis.com/auth/cloud-platform"])
        self.assertTrue(creds.expired, "Initial token state should be expired so google-auth will refresh on demand")

    def test_05_production_client_initialization_credentials_injection(self):
        """PRODUCTION プロファイルで genai.Client に明示的に credentials が渡され、各パラメータが保持されること"""
        adc_data = {
            "type": "authorized_user",
            "client_id": "cid",
            "client_secret": "sec",
            "refresh_token": "ref",
            "quota_project_id": "q-proj"
        }
        mock_file = self._create_mock_adc(adc_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        profile = Profile(
            id="prod_01",
            name="本番クリニック",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-2.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="real-gcp-project-123",
            api_verification_status="verified"
        )

        ai_client = AIClient(profile, timeout_ms=30000)
        client = ai_client.client
        self.assertIsNotNone(client)
        # Verify credentials passed into internal ApiClient
        self.assertIsNotNone(client._api_client._credentials)
        self.assertEqual(client._api_client._credentials.client_id, "cid")
        self.assertEqual(client._api_client._credentials.quota_project_id, "q-proj")

    def test_06_test_environment_unaffected_and_no_adc_loading(self):
        """TEST 環境 (Google AI Studio) では ADC ローダーが呼び出されず、従来の API キー経路が完全に機能すること"""
        profile = Profile(
            id="test_01",
            name="テスト環境",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="",
            auth_type="api_key",
            credential_ref="mock_ref",
            project_id=""
        )

        with mock.patch("ai_client._load_authorized_user_credentials") as mock_adc_loader:
            ai_client = AIClient(profile, api_key="test_api_key_value")
            self.assertIsNotNone(ai_client.client)
            mock_adc_loader.assert_not_called()

    # -------------------------------------------------------------------------
    # 2. 異常系テスト (Abnormal Cases)
    # -------------------------------------------------------------------------

    def test_07_error_when_google_application_credentials_file_not_found(self):
        """GOOGLE_APPLICATION_CREDENTIALS で指定したファイルが存在しない場合、安全に FileNotFoundError で停止すること"""
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.join(self.temp_dir.name, "non_existent.json")
        with self.assertRaises(FileNotFoundError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("見つかりません", str(ctx.exception))

    def test_08_error_when_standard_adc_not_found(self):
        """標準ADCファイルが存在しない場合、推測せず FileNotFoundError で安全停止すること"""
        if "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
        os.environ["CLOUDSDK_CONFIG"] = os.path.join(self.temp_dir.name, "empty_dir")
        with self.assertRaises(FileNotFoundError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("見つかりません", str(ctx.exception))

    def test_09_error_when_appdata_missing_and_no_env_vars(self):
        """APPDATA も CLOUDSDK_CONFIG も GOOGLE_APPLICATION_CREDENTIALS もない場合、RuntimeError で停止すること"""
        if "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
        if "CLOUDSDK_CONFIG" in os.environ:
            del os.environ["CLOUDSDK_CONFIG"]
        if "APPDATA" in os.environ:
            del os.environ["APPDATA"]

        with self.assertRaises(RuntimeError) as ctx:
            get_standard_adc_path()
        self.assertIn("標準ADCパスを決定できません", str(ctx.exception))

    def test_10_error_when_adc_json_corrupted(self):
        """ADCファイルのJSON構文が壊れている場合、安全に ValueError で停止すること"""
        corrupted_file = os.path.join(self.temp_dir.name, "corrupted.json")
        with open(corrupted_file, "w", encoding="utf-8") as f:
            f.write("{ invalid json string")
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = corrupted_file

        with self.assertRaises(ValueError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("JSON解析に失敗しました", str(ctx.exception))

    def test_11_explicit_rejection_of_service_account_format(self):
        """service_account 形式のADCを検出した場合、誤解釈せず明示的に ValueError で拒否すること"""
        sa_data = {
            "type": "service_account",
            "project_id": "sa-proj",
            "private_key_id": "pk_123",
            "private_key": "-----BEGIN RSA PRIVATE KEY-----\nMOCK\n-----END RSA PRIVATE KEY-----\n",
            "client_email": "sa@example.iam.gserviceaccount.com"
        }
        mock_file = self._create_mock_adc(sa_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        with self.assertRaises(ValueError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("未対応のADC資格情報形式です", str(ctx.exception))
        self.assertIn("service_account", str(ctx.exception))

    def test_12_explicit_rejection_of_unknown_or_external_formats(self):
        """external_account や未知の形式を検出した場合、明示的に拒否すること"""
        ext_data = {"type": "external_account", "audience": "//iam.googleapis.com/..."}
        mock_file = self._create_mock_adc(ext_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        with self.assertRaises(ValueError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("未対応のADC資格情報形式です", str(ctx.exception))

    def test_13_error_when_required_keys_missing(self):
        """typeはauthorized_userだが refresh_token や client_id が欠損している場合、安全停止すること"""
        incomplete_data = {
            "type": "authorized_user",
            "client_id": "cid_only"
            # missing client_secret and refresh_token
        }
        mock_file = self._create_mock_adc(incomplete_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        with self.assertRaises(ValueError) as ctx:
            _load_authorized_user_credentials()
        self.assertIn("必要な項目が不足しています", str(ctx.exception))

    def test_14_no_fallback_to_google_auth_default_on_failure(self):
        """ADC読み込み失敗時に、裏で google.auth.default() へフォールバックしないこと"""
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = os.path.join(self.temp_dir.name, "missing.json")
        import google.auth

        with mock.patch("google.auth.default") as mock_default:
            with self.assertRaises(FileNotFoundError):
                _load_authorized_user_credentials()
            mock_default.assert_not_called()

    # -------------------------------------------------------------------------
    # 3. gcloud 起動経路の完全排除検証 (No gcloud / No subprocess verification)
    # -------------------------------------------------------------------------

    def test_15_no_gcloud_subprocess_or_get_project_id_during_production_init(self):
        """PRODUCTIONクライアント生成から初期化まで、gcloud.cmd や _cloud_sdk.get_project_id が一切呼ばれないこと"""
        import subprocess
        from google.auth import _cloud_sdk
        import google.auth

        adc_data = {
            "type": "authorized_user",
            "client_id": "cid",
            "client_secret": "sec",
            "refresh_token": "ref",
            "quota_project_id": "q-proj"
        }
        mock_file = self._create_mock_adc(adc_data)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = mock_file

        profile = Profile(
            id="prod_test",
            name="本番テスト",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-2.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="my-gcp-project",
            api_verification_status="verified"
        )

        with mock.patch("subprocess.check_output") as mock_subp:
            with mock.patch("google.auth._cloud_sdk.get_project_id") as mock_gpid:
                with mock.patch("google.auth.default") as mock_default:
                    client_wrapper = AIClient(profile)
                    self.assertIsNotNone(client_wrapper.client)

                    # Verify 0 calls to subprocess, get_project_id, and google.auth.default
                    mock_subp.assert_not_called()
                    mock_gpid.assert_not_called()
                    mock_default.assert_not_called()


if __name__ == "__main__":
    unittest.main()
