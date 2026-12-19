"""Phase 2A ステップ3 (GUI・config_manager・main.py 連携) 単体テスト。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from ai_client import Profile
from app_logger import PrivacySanitizingFilter
from app_paths import get_keyring_service_name
from config_manager import (
    CURRENT_PROFILES_VERSION,
    DPAPI_MAGIC,
    ConfigManager,
    ProfilesStatus,
    unpack_and_verify_profiles_payload,
)
from profile_dialog_ctk import (
    DEFAULT_BEDROCK_MODEL,
    ENV_LABEL_PROD,
    ENV_LABEL_TEST,
    PROVIDER_LABEL_AMIVOICE_BEDROCK,
    PROVIDER_LABEL_VERTEX_PROD,
    ProfileSettingsDialog,
    mask_sensitive_text,
)


def _make_amivoice_profile(**overrides) -> dict:
    base = {
        "id": "p_zdr_1",
        "name": "本番 - AmiVoice + Bedrock",
        "environment": "PRODUCTION",
        "provider": "amivoice_bedrock",
        "model": DEFAULT_BEDROCK_MODEL,
        "region": "ap-northeast-1",
        "auth_type": "dual_api_key",
        "credential_ref": "cred_zdr_1",
        "project_id": "",
        "stt_engine": "-a-medical",
        "diarization_enabled": True,
        "is_active": True,
        "api_verification_status": "verified",
    }
    base.update(overrides)
    return base


class TestConfigManagerAmiVoiceBedrock(unittest.TestCase):
    """config_manager の amivoice_bedrock 本番国内リージョン・モデル検証テスト"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = ConfigManager()
        self.cfg.profiles_path = os.path.join(self._tmp.name, "profiles.dat")

    def tearDown(self):
        self._tmp.cleanup()

    def test_validate_prod_amivoice_bedrock_tokyo_jp_passes(self):
        p = _make_amivoice_profile()
        self.cfg.validate_profile_entry(p)

    def test_validate_prod_amivoice_bedrock_rejects_non_tokyo_region(self):
        for bad_region in ("us-east-1", "asia-northeast1", "", "global"):
            with self.subTest(region=bad_region):
                p = _make_amivoice_profile(region=bad_region)
                with self.assertRaises(ValueError):
                    self.cfg.validate_profile_entry(p)

    def test_validate_prod_amivoice_bedrock_rejects_non_jp_model(self):
        p = _make_amivoice_profile(model="global.anthropic.claude-sonnet-4-6")
        with self.assertRaises(ValueError):
            self.cfg.validate_profile_entry(p)

    def test_pack_and_unpack_prod_amivoice_bedrock_valid(self):
        profiles = [_make_amivoice_profile()]
        raw = DPAPI_MAGIC + bytes([CURRENT_PROFILES_VERSION]) + json.dumps(profiles).encode("utf-8")
        with patch("config_manager.dpapi_decrypt", side_effect=lambda b: b):
            loaded, status, details = unpack_and_verify_profiles_payload(raw)
        self.assertEqual(status, ProfilesStatus.VALID)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["provider"], "amivoice_bedrock")
        self.assertEqual(details, {})

    def test_pack_and_unpack_prod_amivoice_bedrock_bad_region_triggers_violation(self):
        profiles = [_make_amivoice_profile(region="us-west-2")]
        raw = DPAPI_MAGIC + bytes([CURRENT_PROFILES_VERSION]) + json.dumps(profiles).encode("utf-8")
        with patch("config_manager.dpapi_decrypt", side_effect=lambda b: b):
            _, status, details = unpack_and_verify_profiles_payload(raw)
        self.assertEqual(status, ProfilesStatus.REGION_VIOLATION)
        self.assertEqual(details["invalid_profiles"][0]["region"], "us-west-2")

    def test_v1_profiles_dat_reads_cleanly_and_upgrades_to_v2_on_save(self):
        """旧版 v1 (MESA_DAT\\x01) をそのまま正常読込し、保存時は v2 (MESA_DAT\\x02) へ安全移行すること"""
        legacy_v1_profiles = [
            {
                "id": "p_legacy_1",
                "name": "旧版 Vertex AI (東京)",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "proj-legacy",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        raw_v1 = DPAPI_MAGIC + b"\x01" + json.dumps(legacy_v1_profiles).encode("utf-8")
        with open(self.cfg.profiles_path, "wb") as f:
            f.write(raw_v1)

        with patch("config_manager.dpapi_decrypt", side_effect=lambda b: b), \
             patch("config_manager.dpapi_encrypt", side_effect=lambda b: b):
            loaded, status, details = self.cfg.load_profiles_with_status()
            self.assertEqual(status, ProfilesStatus.VALID)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["id"], "p_legacy_1")
            self.assertEqual(details, {})

            # 保存時は一律 v2 ヘッダで書き出されること
            self.cfg.save_profiles(loaded)

        with open(self.cfg.profiles_path, "rb") as f:
            upgraded_raw = f.read()
        self.assertTrue(upgraded_raw.startswith(b"MESA_DAT\x02"))


class TestProfileDialogDualKeyAndZdr(unittest.TestCase):
    """ProfileSettingsDialog の 2鍵管理・ロールバック・ADC分離・マスク検証"""

    def _build_headless_dialog(self, profiles: list[dict], *, initial_profiles: list[dict] | None = None):
        dlg = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dlg.profiles = copy.deepcopy(profiles)
        dlg.initial_profiles_json = json.dumps(
            copy.deepcopy(initial_profiles if initial_profiles is not None else profiles),
            sort_keys=True,
        )
        dlg.current_profile_index = 0
        dlg._get_selected_index = MagicMock(side_effect=lambda: dlg.current_profile_index)
        dlg.pending_api_keys = {}
        dlg.pending_delete_credentials = set()
        dlg.on_profile_activated = None
        dlg.config_manager = MagicMock()
        dlg.config_manager.is_profiles_save_permitted.return_value = True
        dlg.logger = MagicMock()
        dlg._sync_form_into_current_profile = MagicMock()
        dlg._refresh_profile_list = MagicMock()
        dlg._update_status_display_for_current = MagicMock()
        dlg._update_activate_button_state = MagicMock()
        return dlg

    def test_mask_sensitive_text_masks_bedrock_aws_and_amivoice_secrets(self):
        PrivacySanitizingFilter.register_secret("AMIVOICE_SUPER_SECRET_HEX_9988776655")
        raw = (
            "Auth failed: Bearer ABSKQmV3cm9ja0tleUV4YW1wbGUxMjM0NTY3ODkw "
            "u=AMIVOICE_SUPER_SECRET_HEX_9988776655 AKIAIOSFODNN7EXAMPLE"
        )
        masked = mask_sensitive_text(raw)
        self.assertNotIn("ABSKQmV3cm9ja0tleUV4YW1wbGUxMjM0NTY3ODkw", masked)
        self.assertNotIn("AMIVOICE_SUPER_SECRET_HEX_9988776655", masked)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", masked)

    def test_resolve_provider_from_choice_handles_prod_and_test(self):
        dlg = self._build_headless_dialog([])
        self.assertEqual(
            dlg._resolve_provider_from_choice(PROVIDER_LABEL_AMIVOICE_BEDROCK, "PRODUCTION"),
            "amivoice_bedrock",
        )
        self.assertEqual(
            dlg._resolve_provider_from_choice(PROVIDER_LABEL_AMIVOICE_BEDROCK, "TEST"),
            "amivoice_bedrock",
        )
        self.assertEqual(
            dlg._resolve_provider_from_choice(PROVIDER_LABEL_VERTEX_PROD, "PRODUCTION"),
            "vertex_ai",
        )
        # PRODUCTION では Google AI Studio 選択を拒否しフォールバック
        self.assertEqual(
            dlg._resolve_provider_from_choice("Google AI Studio", "PRODUCTION", fallback_provider="amivoice_bedrock"),
            "amivoice_bedrock",
        )
        self.assertEqual(
            dlg._resolve_provider_from_choice("Google AI Studio", "PRODUCTION", fallback_provider="vertex_ai"),
            "vertex_ai",
        )

    def test_commit_storage_new_dual_key_profile_registers_both_slots(self):
        new_p = _make_amivoice_profile(credential_ref="cred_new_zdr")
        dlg = self._build_headless_dialog([new_p], initial_profiles=[])
        dlg.pending_api_keys["cred_new_zdr:stt"] = "amivoice_key_001"
        dlg.pending_api_keys["cred_new_zdr:llm"] = "ABSK_bedrock_key_001"

        stored = {}

        def fake_set(svc, acct, val):
            stored[(svc, acct)] = val

        with patch("keyring.set_password", side_effect=fake_set), \
             patch("keyring.delete_password") as mock_del:
            dlg._commit_storage()

        svc = get_keyring_service_name()
        self.assertEqual(stored[(svc, "cred_new_zdr:stt")], "amivoice_key_001")
        self.assertEqual(stored[(svc, "cred_new_zdr:llm")], "ABSK_bedrock_key_001")
        mock_del.assert_not_called()
        dlg.config_manager.save_profiles.assert_called_once()

    def test_commit_storage_partial_llm_key_rotation_preserves_stt_and_cleans_old_ref(self):
        """短期 Bedrock キー更新時（LLMのみ変更）に既存 STT キーを引き継ぎ、旧refの2鍵を削除すること"""
        p = _make_amivoice_profile(credential_ref="cred_old_zdr")
        dlg = self._build_headless_dialog([p], initial_profiles=[p])
        # Bedrock キーのみ更新
        dlg.pending_api_keys["cred_old_zdr:llm"] = "ABSK_new_12h_token"

        svc = get_keyring_service_name()
        keyring_store = {
            (svc, "cred_old_zdr:stt"): "existing_amivoice_key",
            (svc, "cred_old_zdr:llm"): "ABSK_expired_12h_token",
        }

        def fake_get(s, a):
            return keyring_store.get((s, a))

        def fake_set(s, a, v):
            keyring_store[(s, a)] = v

        def fake_del(s, a):
            keyring_store.pop((s, a), None)

        with patch("keyring.get_password", side_effect=fake_get), \
             patch("keyring.set_password", side_effect=fake_set), \
             patch("keyring.delete_password", side_effect=fake_del):
            dlg._commit_storage()

        new_ref = dlg.profiles[0]["credential_ref"]
        self.assertNotEqual(new_ref, "cred_old_zdr")
        self.assertEqual(keyring_store[(svc, f"{new_ref}:stt")], "existing_amivoice_key")
        self.assertEqual(keyring_store[(svc, f"{new_ref}:llm")], "ABSK_new_12h_token")
        # 旧スロットは両方削除されていること
        self.assertNotIn((svc, "cred_old_zdr:stt"), keyring_store)
        self.assertNotIn((svc, "cred_old_zdr:llm"), keyring_store)

    def test_commit_storage_dual_key_rollback_on_save_failure_preserves_old_keys(self):
        p = _make_amivoice_profile(credential_ref="cred_old_zdr")
        dlg = self._build_headless_dialog([p], initial_profiles=[p])
        dlg.pending_api_keys["cred_old_zdr:llm"] = "ABSK_new_token"
        dlg.config_manager.save_profiles.side_effect = IOError("disk full")

        svc = get_keyring_service_name()
        keyring_store = {
            (svc, "cred_old_zdr:stt"): "existing_amivoice_key",
            (svc, "cred_old_zdr:llm"): "ABSK_old_token",
        }

        with patch("keyring.get_password", side_effect=lambda s, a: keyring_store.get((s, a))), \
             patch("keyring.set_password", side_effect=lambda s, a, v: keyring_store.__setitem__((s, a), v)), \
             patch("keyring.delete_password", side_effect=lambda s, a: keyring_store.pop((s, a), None)):
            with self.assertRaises(IOError):
                dlg._commit_storage()

        # ref は元に戻り、旧2鍵は完全保全、新キーはロールバック削除されていること
        self.assertEqual(dlg.profiles[0]["credential_ref"], "cred_old_zdr")
        self.assertEqual(
            keyring_store,
            {
                (svc, "cred_old_zdr:stt"): "existing_amivoice_key",
                (svc, "cred_old_zdr:llm"): "ABSK_old_token",
            },
        )

    def test_clone_and_delete_dual_key_profile(self):
        p = _make_amivoice_profile(credential_ref="cred_src_zdr")
        dlg = self._build_headless_dialog([p])
        svc = get_keyring_service_name()
        keyring_store = {
            (svc, "cred_src_zdr:stt"): "ami_secret",
            (svc, "cred_src_zdr:llm"): "bedrock_secret",
        }

        with patch("keyring.get_password", side_effect=lambda s, a: keyring_store.get((s, a))):
            dlg.clone_profile()

        self.assertEqual(len(dlg.profiles), 2)
        cloned_ref = dlg.profiles[1]["credential_ref"]
        self.assertNotEqual(cloned_ref, "cred_src_zdr")
        self.assertEqual(dlg.pending_api_keys[f"{cloned_ref}:stt"], "ami_secret")
        self.assertEqual(dlg.pending_api_keys[f"{cloned_ref}:llm"], "bedrock_secret")

        # 元プロファイル削除時は :stt と :llm の両方が削除予約される
        dlg.current_profile_index = 0
        with patch("profile_dialog_ctk.messagebox.askyesno", return_value=True):
            dlg.delete_profile()

        self.assertIn("cred_src_zdr:stt", dlg.pending_delete_credentials)
        self.assertIn("cred_src_zdr:llm", dlg.pending_delete_credentials)

    def test_adc_revoke_does_not_invalidate_prod_amivoice_bedrock_profile(self):
        p_vertex = {
            "id": "p_vertex",
            "name": "PROD Vertex",
            "environment": "PRODUCTION",
            "provider": "vertex_ai",
            "model": "gemini-2.5-flash",
            "region": "asia-northeast1",
            "auth_type": "adc",
            "credential_ref": "",
            "project_id": "proj-1",
            "is_active": False,
            "api_verification_status": "verified",
        }
        p_zdr = _make_amivoice_profile(id="p_zdr", api_verification_status="verified")
        dlg = self._build_headless_dialog([p_vertex, p_zdr])
        dlg.config_manager.load_profiles_with_status.return_value = ([copy.deepcopy(p_vertex), copy.deepcopy(p_zdr)], "normal", {})

        ok = dlg._invalidate_all_prod_profiles_to_unverified()
        self.assertTrue(ok)
        # Vertex AI は unverified に失効、AmiVoice + Bedrock は verified 維持
        self.assertEqual(dlg.profiles[0]["api_verification_status"], "unverified")
        self.assertEqual(dlg.profiles[1]["api_verification_status"], "verified")

        saved_disk = dlg.config_manager.save_profiles.call_args[0][0]
        self.assertEqual(saved_disk[0]["api_verification_status"], "unverified")
        self.assertEqual(saved_disk[1]["api_verification_status"], "verified")


class TestMainReadinessForAmiVoiceBedrock(unittest.TestCase):
    """main.py の録音前レディネス検査における amivoice_bedrock 対応テスト"""

    def _build_minimal_app(self, profile: Profile):
        from main import MeSAPrototypeApp
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.config_manager = None
        app.current_env = profile.environment
        app.active_profile = profile
        app.vault_manager = MagicMock()
        app.vault_manager.is_transmission_permitted.return_value = True
        app.vault_status = MagicMock(value="HEALTHY")
        app.active_key = b"k" * 32
        app.active_key_info = {"key_id": "test_key"}
        app.get_active_profile = MagicMock(return_value=profile)
        return app

    def test_readiness_passes_for_prod_amivoice_bedrock_with_both_keys(self):
        prof = Profile(**_make_amivoice_profile())
        app = self._build_minimal_app(prof)
        svc = get_keyring_service_name()
        store = {
            (svc, "cred_zdr_1:stt"): "ami_key",
            (svc, "cred_zdr_1:llm"): "ABSK_key",
        }
        with patch("keyring.get_password", side_effect=lambda s, a: store.get((s, a))):
            ok, title, _, _ = app._check_recording_readiness()
        self.assertTrue(ok, msg=f"unexpected reject: {title}")

    def test_readiness_rejects_missing_llm_key(self):
        prof = Profile(**_make_amivoice_profile())
        app = self._build_minimal_app(prof)
        svc = get_keyring_service_name()
        store = {(svc, "cred_zdr_1:stt"): "ami_key"}
        with patch("keyring.get_password", side_effect=lambda s, a: store.get((s, a))):
            ok, title, _, short = app._check_recording_readiness()
        self.assertFalse(ok)
        self.assertIn("APIキー未設定", title)
        self.assertIn("APIキー未設定", short)

    def test_readiness_rejects_non_jp_model_in_prod(self):
        prof = Profile(**_make_amivoice_profile(model="global.anthropic.claude-sonnet-4-6"))
        app = self._build_minimal_app(prof)
        ok, title, _, _ = app._check_recording_readiness()
        self.assertFalse(ok)
        self.assertIn("モデル制限違反", title)

    def test_readiness_rejects_non_tokyo_region_in_prod(self):
        prof = Profile(**_make_amivoice_profile(region="us-east-1"))
        app = self._build_minimal_app(prof)
        ok, title, _, _ = app._check_recording_readiness()
        self.assertFalse(ok)
        self.assertIn("リージョン制限違反", title)


class TestWindowsCredWriteChunkedSecrets(unittest.TestCase):
    """Windows CredWrite (2,560B 上限) を超える長尺 Bedrock 短期キーの分割保存・復元・削除テスト"""

    def _make_win_keyring_mock(self):
        store: dict[tuple[str, str], str] = {}

        class FakeWinKeyring:
            @staticmethod
            def set_password(svc: str, acct: str, pw: str):
                if len(pw.encode("utf-16-le")) > 2560:
                    raise RuntimeError("(1783, 'CredWrite', 'スタブは正しくないデータを受信しました。')")
                store[(svc, acct)] = pw

            @staticmethod
            def get_password(svc: str, acct: str):
                return store.get((svc, acct))

            @staticmethod
            def delete_password(svc: str, acct: str):
                if (svc, acct) not in store:
                    raise KeyError(acct)
                del store[(svc, acct)]

        return FakeWinKeyring, store

    def test_long_bedrock_key_roundtrip_and_clean_delete(self):
        from providers.credentials import CredentialSlot, ProfileCredentialStore

        fake_kr, backing = self._make_win_keyring_mock()
        cs = ProfileCredentialStore(service_name="MeSA_Test", keyring_module=fake_kr)

        # 約 1,800 文字 (UTF-16LE で 3,600B > Windows 2,560B 上限)
        long_bedrock_key = "ABSK" + ("X9aB7cD2eF" * 180)
        cs.set_secret("cred_long_1", long_bedrock_key, CredentialSlot.LLM)

        # 分割エントリとマーカーが格納され、すべて 2,560B 以下
        self.assertIn(("MeSA_Test", "cred_long_1:llm"), backing)
        self.assertIn(("MeSA_Test", "cred_long_1:llm:part0"), backing)
        self.assertIn(("MeSA_Test", "cred_long_1:llm:part1"), backing)

        # 復元結果は完全一致
        self.assertEqual(cs.get_secret("cred_long_1", CredentialSlot.LLM), long_bedrock_key)

        # チャンク欠損時は Fail-Closed (None)
        saved_part1 = backing.pop(("MeSA_Test", "cred_long_1:llm:part1"))
        self.assertIsNone(cs.get_secret("cred_long_1", CredentialSlot.LLM))
        backing[("MeSA_Test", "cred_long_1:llm:part1")] = saved_part1

        # 削除時は全チャンク含めて完全に消えること
        self.assertTrue(cs.delete_secret("cred_long_1", CredentialSlot.LLM))
        self.assertEqual(backing, {})

    def test_profile_dialog_commit_and_rollback_with_long_bedrock_key(self):
        fake_kr, backing = self._make_win_keyring_mock()
        long_bedrock_key = "ABSK" + ("Q1w2E3r4T5" * 165)

        p = _make_amivoice_profile(credential_ref="cred_long_dlg")
        dlg = TestProfileDialogDualKeyAndZdr()._build_headless_dialog([p], initial_profiles=[])
        dlg.pending_api_keys["cred_long_dlg:stt"] = "amivoice_short_key"
        dlg.pending_api_keys["cred_long_dlg:llm"] = long_bedrock_key

        with patch("profile_dialog_ctk.keyring", fake_kr):
            dlg._commit_storage()

        from providers.credentials import CredentialSlot, ProfileCredentialStore
        cs = ProfileCredentialStore(keyring_module=fake_kr)
        self.assertEqual(cs.get_secret("cred_long_dlg", CredentialSlot.STT), "amivoice_short_key")
        self.assertEqual(cs.get_secret("cred_long_dlg", CredentialSlot.LLM), long_bedrock_key)

        # 保存失敗時のロールバックでも全チャンクが残らないこと
        p2 = _make_amivoice_profile(id="p_zdr_2", credential_ref="cred_long_rb")
        dlg2 = TestProfileDialogDualKeyAndZdr()._build_headless_dialog([p2], initial_profiles=[])
        dlg2.pending_api_keys["cred_long_rb:stt"] = "ami_2"
        dlg2.pending_api_keys["cred_long_rb:llm"] = long_bedrock_key
        dlg2.config_manager.save_profiles.side_effect = IOError("write failed")

        with patch("profile_dialog_ctk.keyring", fake_kr):
            with self.assertRaises(IOError):
                dlg2._commit_storage()

        for (_, acct) in backing:
            self.assertFalse(acct.startswith("cred_long_rb"))


if __name__ == "__main__":
    unittest.main()
