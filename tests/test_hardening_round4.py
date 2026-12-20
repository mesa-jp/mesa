"""
tests/test_hardening_round4.py
Hardening Round 4 回帰テストスイート:
- config_manager.py (DPAPI argtypes/restype & 空バイト列含むラウンドトリップ、PROD許可プロバイダ/jp.*読込・保存一貫検証、app_settings回復時旧詳細クリア、dictionary.enabled非bool安全側無効化、フルパス非露出、ロガー名統一、Docstring整合)
- providers/gemini_provider.py (response.text例外防御・検証順序、Enum finish_reason、error_code/error_type統一、test_connectionサニタイズ、api_keyシークレット登録、model非空検証、get_actual_endpoint補完統一)
- ai_client.py (ADC utf-8-sig・refresh_token/client_secretシークレット登録、temperature案内モデル併記)
- model_catalog.py (temperature finite/0.0〜2.0/bool防御、空リストフォールバック、utf-8-sig)
"""

import enum
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from google.genai import errors

import ai_client
import app_paths
import config_manager
from app_logger import PrivacySanitizingFilter
from config_manager import (
    CURRENT_PROFILES_VERSION,
    DPAPI_MAGIC,
    ConfigManager,
    ProfileSecurityError,
    ProfilesStatus,
    dpapi_decrypt,
    dpapi_encrypt,
    unpack_and_verify_profiles_payload,
)
from model_catalog import (
    FALLBACK_PROVIDER_CANDIDATES,
    _validate_catalog_schema,
    get_provider_model_candidates,
    load_model_catalog_with_status,
    resolve_temperature_for_model,
)
from providers.gemini_provider import GeminiSoapProvider, run_gemini_audio_inference


class _FakeFinishReason(enum.Enum):
    STOP = "STOP"
    SAFETY = "SAFETY"


class _RaisingTextResponse:
    def __init__(self, candidates, model_version="gemini-3.8-flash"):
        self.candidates = candidates
        self.model_version = model_version

    @property
    def text(self):
        raise ValueError("Quick accessor blocked by safety filter")


class TestConfigManagerHardeningRound4(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r4_cfg_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir
        self.cm = ConfigManager()

    def tearDown(self):
        if self.orig_localapp is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
    def test_dpapi_argtypes_configured_and_roundtrip_including_empty_bytes(self):
        self.assertIsNotNone(config_manager._crypt32.CryptProtectData.argtypes)
        self.assertIsNotNone(config_manager._crypt32.CryptProtectData.restype)
        self.assertIsNotNone(config_manager._crypt32.CryptUnprotectData.argtypes)
        self.assertIsNotNone(config_manager._crypt32.CryptUnprotectData.restype)
        self.assertIsNotNone(config_manager._kernel32.LocalFree.argtypes)
        self.assertIsNotNone(config_manager._kernel32.LocalFree.restype)

        for payload in (b"", b"hello dpapi", json.dumps([{"k": "日本語"}]).encode("utf-8")):
            enc = dpapi_encrypt(payload)
            self.assertIsInstance(enc, bytes)
            self.assertGreater(len(enc), 0)
            self.assertEqual(dpapi_decrypt(enc), payload)

    def test_prod_rejects_google_ai_studio_and_non_jp_bedrock_on_save_and_load(self):
        bad_ai_studio_prod = {
            "id": "bad1",
            "name": "Bad Studio PROD",
            "environment": "PRODUCTION",
            "provider": "google_ai_studio",
            "model": "gemini-3.8-flash",
            "region": "asia-northeast1",
            "auth_type": "api_key",
            "credential_ref": "c1",
            "project_id": "",
        }
        with self.assertRaises(ValueError) as ctx:
            self.cm.validate_profile_entry(bad_ai_studio_prod)
        self.assertIn("google_ai_studio", str(ctx.exception))

        raw_studio = DPAPI_MAGIC + bytes([CURRENT_PROFILES_VERSION]) + json.dumps([bad_ai_studio_prod]).encode("utf-8")
        with patch("config_manager.dpapi_decrypt", side_effect=lambda b: b):
            _, status, details = unpack_and_verify_profiles_payload(raw_studio)
        self.assertEqual(status, ProfilesStatus.REGION_VIOLATION)
        self.assertIn("google_ai_studio", details.get("message", ""))

        bad_bedrock_model = {
            "id": "bad2",
            "name": "Bad Bedrock Model PROD",
            "environment": "PRODUCTION",
            "provider": "amivoice_bedrock",
            "model": "global.anthropic.claude-sonnet-4-6",
            "region": "ap-northeast-1",
            "auth_type": "dual_api_key",
            "credential_ref": "c2",
            "project_id": "",
        }
        raw_bedrock = DPAPI_MAGIC + bytes([CURRENT_PROFILES_VERSION]) + json.dumps([bad_bedrock_model]).encode("utf-8")
        with patch("config_manager.dpapi_decrypt", side_effect=lambda b: b):
            _, st_br, det_br = unpack_and_verify_profiles_payload(raw_bedrock)
        self.assertEqual(st_br, ProfilesStatus.REGION_VIOLATION)
        self.assertIn("jp.*", det_br.get("message", ""))

    def test_load_app_settings_clears_stale_error_details_after_recovery(self):
        Path(self.cm.app_settings_path).write_text("{broken json", encoding="utf-8")
        _, st_bad, det_bad = self.cm.load_app_settings_with_status()
        self.assertEqual(st_bad, "corrupt")
        self.assertIn("error", det_bad)
        self.assertIn("backup_path", det_bad)

        Path(self.cm.app_settings_path).write_text(json.dumps({"security": {}}), encoding="utf-8")
        _, st_ok, det_ok = self.cm.load_app_settings_with_status()
        self.assertEqual(st_ok, "valid")
        self.assertEqual(det_ok, {})
        self.assertEqual(self.cm.get_app_settings_details(), {})

    def test_load_dictionary_non_bool_enabled_defaults_to_false(self):
        for bad_enabled in ("false", "true", "0", 1, None, []):
            Path(self.cm.dict_path).write_text(
                json.dumps({"enabled": bad_enabled, "instruction": "inst", "terms": []}),
                encoding="utf-8",
            )
            loaded = self.cm.load_dictionary()
            self.assertIs(loaded["enabled"], False, msg=f"bad_enabled={bad_enabled!r}")

    def test_error_messages_do_not_leak_full_path_and_docstring_v2(self):
        self.assertIn("MESA_DAT\\x02", self.cm.save_profiles.__doc__)

        secret_user_dir = r"C:\Users\DoctorAlice\AppData\Local\MedicalSOAPAssistant\config"
        with patch("config_manager.atomic_write_bytes", side_effect=OSError(f"denied {secret_user_dir}\\profiles.dat")):
            with self.assertRaises(ProfileSecurityError) as ctx:
                self.cm.save_profiles([])
        self.assertNotIn("DoctorAlice", str(ctx.exception))

        with patch("config_manager.atomic_write_json", side_effect=OSError(f"denied {secret_user_dir}\\dictionary.json")):
            with self.assertRaises(RuntimeError) as ctx_d:
                self.cm.save_dictionary({"enabled": True, "terms": []})
        self.assertNotIn("DoctorAlice", str(ctx_d.exception))

    def test_config_logger_follows_keyring_service_name(self):
        orig = app_paths._OVERRIDE_KEYRING_SERVICE_NAME
        app_paths._OVERRIDE_KEYRING_SERVICE_NAME = "MeSA_CustomCfgLog"
        try:
            lg = config_manager._get_config_logger()
            self.assertEqual(lg.name, "MeSA_CustomCfgLog")
        finally:
            app_paths._OVERRIDE_KEYRING_SERVICE_NAME = orig


class TestGeminiProviderHardeningRound4(unittest.TestCase):
    def tearDown(self):
        PrivacySanitizingFilter.unregister_secret("AIzaSecretForRound4TestKey999")

    def test_safety_blocked_response_with_raising_text_and_enum_finish_reason(self):
        sdk_safety = MagicMock()
        sdk_safety.models.generate_content.return_value = _RaisingTextResponse(
            candidates=[MagicMock(finish_reason=_FakeFinishReason.SAFETY)]
        )
        res_safety, _ = run_gemini_audio_inference(
            sdk_client=sdk_safety,
            model_name="gemini-3.8-flash",
            audio_bytes=b"OggS",
            mime_type="audio/ogg",
            system_instruction="sys",
            user_prompt="usr",
        )
        self.assertFalse(res_safety["success"])
        self.assertEqual(res_safety["finish_reason"], "SAFETY")
        self.assertEqual(res_safety["error_code"], "API_ERROR")
        self.assertEqual(res_safety["error_type"], "APIError")

        sdk_stop_enum = MagicMock()
        sdk_stop_enum.models.generate_content.return_value = MagicMock(
            candidates=[MagicMock(finish_reason=_FakeFinishReason.STOP)],
            text="S)\nOK",
            model_version="gemini-3.8-flash",
        )
        res_ok, _ = run_gemini_audio_inference(
            sdk_client=sdk_stop_enum,
            model_name="gemini-3.8-flash",
            audio_bytes=b"OggS",
            mime_type="audio/ogg",
            system_instruction="sys",
            user_prompt="usr",
        )
        self.assertTrue(res_ok["success"])
        self.assertEqual(res_ok["finish_reason"], "STOP")

        sdk_empty = MagicMock()
        sdk_empty.models.generate_content.return_value = MagicMock(candidates=[], text="ignored")
        res_empty, _ = run_gemini_audio_inference(
            sdk_client=sdk_empty,
            model_name="gemini-3.8-flash",
            audio_bytes=b"OggS",
            mime_type="audio/ogg",
            system_instruction="sys",
            user_prompt="usr",
        )
        self.assertEqual(res_empty["error_code"], "API_ERROR")
        self.assertEqual(res_empty["error_type"], "APIError")

    def test_validate_profile_model_endpoint_secret_registration_and_sanitized_errors(self):
        no_model = ai_client.Profile(
            "p1", "NoModel", "TEST", "google_ai_studio", "", "", "api_key", "ref1"
        )
        with self.assertRaises(ValueError):
            GeminiSoapProvider(no_model, api_key="dummy-key-123456", genai_client_factory=lambda **kw: MagicMock())

        api_key = "AIzaSecretForRound4TestKey999"
        prof = ai_client.Profile(
            "p2", "Studio", "TEST", "google_ai_studio", "gemini-3.8-flash", "", "api_key", "ref2"
        )
        fake_client = MagicMock()
        fake_client._api_client.get_read_only_http_options.return_value = {}
        with patch.object(PrivacySanitizingFilter, "register_secret") as mock_reg:
            provider = GeminiSoapProvider(prof, api_key=api_key, genai_client_factory=lambda **kw: fake_client)
        mock_reg.assert_called_with(api_key)

        fake_client.models.generate_content.side_effect = RuntimeError(
            r"boom C:\Users\DoctorBob\AppData\Local\secret.dat"
        )
        err_res = provider.test_connection()
        self.assertFalse(err_res["success"])
        self.assertEqual(err_res["error_code"], "SYSTEM_ERROR")
        self.assertNotIn("DoctorBob", err_res["detail"])

        fake_client.models.generate_content.side_effect = errors.ClientError(
            400, {"error": {"message": r"bad C:\Users\DoctorCara\x.txt"}}
        )
        api_err_res = provider.test_connection()
        self.assertEqual(api_err_res["error_code"], "API_ERROR")
        self.assertNotIn("DoctorCara", api_err_res["detail"])

        vprof = ai_client.Profile(
            "p3", "Vertex", "TEST", "vertex_ai", "gemini-3.8-flash", "", "adc", "", project_id="proj-1"
        )
        vprov = GeminiSoapProvider(
            vprof,
            adc_loader=lambda: MagicMock(),
            genai_client_factory=lambda **kw: fake_client,
        )
        self.assertEqual(vprov.get_actual_endpoint(), "asia-northeast1-aiplatform.googleapis.com")


class TestAIClientHardeningRound4(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r4_ai_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_adc_loader_supports_utf8_bom_and_registers_secrets(self):
        adc_path = os.path.join(self.temp_dir, "application_default_credentials.json")
        adc_payload = {
            "type": "authorized_user",
            "refresh_token": "r4-refresh-token-secret-value",
            "client_id": "client-id-123",
            "client_secret": "r4-client-secret-value",
        }
        Path(adc_path).write_text("\ufeff" + json.dumps(adc_payload), encoding="utf-8")

        fake_creds = MagicMock()
        with patch.dict(os.environ, {"GOOGLE_APPLICATION_CREDENTIALS": adc_path}), patch(
            "google.oauth2.credentials.Credentials.from_authorized_user_info", return_value=fake_creds
        ), patch.object(PrivacySanitizingFilter, "register_secret") as mock_reg:
            creds = ai_client._load_authorized_user_credentials()

        self.assertIs(creds, fake_creds)
        registered = [c[0][0] for c in mock_reg.call_args_list]
        self.assertIn("r4-refresh-token-secret-value", registered)
        self.assertIn("r4-client-secret-value", registered)

    def test_temperature_error_mentions_36_and_38_models(self):
        err_400 = errors.ClientError(400, {"error": {"message": "temperature unsupported"}})
        res = ai_client.classify_gemini_api_error(
            err_400, model_name="gemini-3.5-flash", provider="google_ai_studio", temp_val=0.0, context="send"
        )
        self.assertIn("gemini-3.6-flash", res["detail"])
        self.assertIn("gemini-3.8-flash", res["detail"])


class TestModelCatalogHardeningRound4(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r4_cat_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_invalid_temperatures_rejected_in_schema_and_resolver(self):
        for bad_temp in (float("nan"), float("inf"), float("-inf"), -0.1, 2.1, True, "0.0"):
            cat = {
                "providers": {
                    "google_ai_studio": ["gemini-3.5-flash"],
                    "vertex_ai": ["gemini-3.5-flash"],
                },
                "models": {
                    "gemini-3.5-flash": {"send_temperature": True, "temperature": bad_temp},
                },
            }
            self.assertFalse(_validate_catalog_schema(cat), msg=f"schema accepted bad_temp={bad_temp!r}")
            self.assertEqual(
                resolve_temperature_for_model("gemini-3.5-flash", cat, "ok"),
                (None, "catalog_unavailable"),
                msg=f"resolver accepted bad_temp={bad_temp!r}",
            )

    def test_empty_provider_candidates_fallback_and_utf8_bom_load(self):
        empty_cat = {
            "providers": {
                "google_ai_studio": [],
                "vertex_ai": ["gemini-3.8-flash"],
            },
            "models": {},
        }
        self.assertEqual(
            get_provider_model_candidates("google_ai_studio", empty_cat),
            FALLBACK_PROVIDER_CANDIDATES["google_ai_studio"],
        )

        bom_path = os.path.join(self.temp_dir, "model_catalog.json")
        valid_cat = {
            "providers": {
                "google_ai_studio": ["gemini-3.8-flash"],
                "vertex_ai": ["gemini-3.8-flash"],
            },
            "models": {
                "gemini-3.8-flash": {"send_temperature": False},
            },
        }
        Path(bom_path).write_text("\ufeff" + json.dumps(valid_cat), encoding="utf-8")
        data, status, _ = load_model_catalog_with_status(bom_path)
        self.assertEqual(status, "ok")
        self.assertEqual(data["providers"]["google_ai_studio"], ["gemini-3.8-flash"])


if __name__ == "__main__":
    unittest.main()
