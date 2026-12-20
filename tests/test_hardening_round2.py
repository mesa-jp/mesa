"""Regression tests for hardening round 2 (settings_transfer, key_vault_manager, credentials, app_logger)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

import app_logger
import app_paths
import config_manager
import key_vault_manager
import settings_transfer
from providers.credentials import (
    CHUNKED_SECRET_PREFIX,
    CredentialSlot,
    ProfileCredentialStore,
)


class _DictKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str):
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        key = (service, username)
        if key not in self.store:
            raise KeyError("not found")
        del self.store[key]


class TestSettingsTransferHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        app_paths.set_override_app_data_root(self._root)
        self.cm = config_manager.ConfigManager()

    def tearDown(self) -> None:
        app_paths.set_override_app_data_root(None)
        self._tmp.cleanup()

    def test_utf8_bom_import_nonstring_metadata_and_empty_readings_allowed(self) -> None:
        payload = {
            "format": settings_transfer.BACKUP_FORMAT,
            "schema_version": 1,
            "app_version": {"bad": "dict"},
            "exported_at": ["bad", "list"],
            "sections": {
                "prompt": "BOM prompt",
                "dictionary": {
                    "enabled": True,
                    "instruction": "inst",
                    "terms": [
                        {"canonical": "COPD", "readings": [], "category": "疾患名"}
                    ],
                },
            },
        }
        p = self._root / "bom_backup.json"
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8-sig")

        parsed = settings_transfer.parse_and_validate_backup(p)
        self.assertEqual(parsed.app_version, "")
        self.assertEqual(parsed.exported_at, "")
        self.assertEqual(parsed.prompt, "BOM prompt")
        self.assertEqual(parsed.dictionary["terms"][0]["readings"], [])

    def test_rejects_deeply_nested_json_and_new_forbidden_keys(self) -> None:
        nested: object = {"minigui_topmost": True}
        for _ in range(settings_transfer.MAX_SCAN_DEPTH + 5):
            nested = {"wrap": nested}
        deep_path = self._root / "deep.json"
        deep_path.write_text(
            json.dumps(
                {
                    "format": settings_transfer.BACKUP_FORMAT,
                    "schema_version": 1,
                    "sections": {"general_settings": nested},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.parse_and_validate_backup(deep_path)

        for key in ("security", "profile_id", "endpoint"):
            with self.subTest(forbidden_key=key):
                bad_path = self._root / f"bad_{key}.json"
                bad_path.write_text(
                    json.dumps(
                        {
                            "format": settings_transfer.BACKUP_FORMAT,
                            "schema_version": 1,
                            "sections": {
                                "general_settings": {"minigui_topmost": True},
                                key: "x",
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(settings_transfer.SettingsTransferError):
                    settings_transfer.parse_and_validate_backup(bad_path)

    def test_apply_prevents_partial_import_when_app_settings_corrupt(self) -> None:
        self.cm.save_soap_instructions("ORIGINAL_PROMPT")
        Path(self.cm.app_settings_path).write_text("{broken json", encoding="utf-8")
        # Force reload to mark status CORRUPT
        self.cm.load_app_settings_with_status()

        parsed = settings_transfer.ParsedSettingsBackup(
            source_path="dummy.json",
            app_version="2.3.0-beta.1",
            exported_at="2026-12-20T00:00:00+09:00",
            prompt="NEW_PROMPT",
            dictionary=None,
            general_settings={"minigui_topmost": False},
        )
        with self.assertRaises(settings_transfer.SettingsTransferError):
            settings_transfer.apply_settings_backup(self.cm, parsed)
        # Prompt must remain untouched
        self.assertEqual(self.cm.load_soap_instructions(), "ORIGINAL_PROMPT")


class TestKeyVaultHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self.config_dir = self._root / "config"
        self.records_dir = self._root / "records"
        self.config_dir.mkdir()
        self.records_dir.mkdir()
        self.mgr = key_vault_manager.KeyringVaultManager(service_name="TestVaultR2")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_records_dir_listdir_error_fails_closed(self) -> None:
        with patch("key_vault_manager.os.listdir", side_effect=PermissionError("denied")):
            decision = self.mgr.evaluate_initial_setup_state(
                str(self.config_dir),
                str(self.records_dir),
                keys_exist=False,
            )
        self.assertEqual(decision, key_vault_manager.DetectionDecision.INDETERMINATE_INIT_STATE)

    def test_created_at_rejects_nan_and_infinity_and_allows_omission(self) -> None:
        base = {
            "version": key_vault_manager.VAULT_SCHEMA_VERSION,
            "key_id": "0123456789abcdef",
            "hmac_key": "a" * 64,
        }
        # Omitted created_at is allowed
        ok_res = self.mgr._inspect_payload_string(json.dumps(base))
        self.assertEqual(ok_res.status, key_vault_manager._PayloadStatus.VALID)

        for bad_val in ("NaN", "Infinity", "-Infinity"):
            raw = f'{{"version": 1, "key_id": "0123456789abcdef", "hmac_key": "{"a" * 64}", "created_at": {bad_val}}}'
            res = self.mgr._inspect_payload_string(raw)
            self.assertEqual(res.status, key_vault_manager._PayloadStatus.CORRUPT)

    def test_degraded_backup_failed_clears_active_key_info_attribute(self) -> None:
        from keyring.backends.Windows import WinVaultKeyring

        valid_backend = MagicMock(spec=WinVaultKeyring)
        stored: dict[tuple[str, str], str] = {}

        def mock_set(service, username, password):
            if username == key_vault_manager.BACKUP_KEY_USERNAME:
                return
            stored[(service, username)] = password

        with (
            patch("keyring.get_keyring", return_value=valid_backend),
            patch("keyring.set_password", side_effect=mock_set),
            patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))),
        ):
            status, key_info = self.mgr.create_new_vault_keys()

        self.assertEqual(status, key_vault_manager.VaultStatus.DEGRADED_BACKUP_FAILED)
        self.assertIsNotNone(key_info)  # Existing return contract preserved
        self.assertIsNone(self.mgr.active_key_info)  # Instance attr stays Fail-Closed

    def test_fetch_key_payload_prioritizes_winerror_1168(self) -> None:
        err = OSError(" localized failure ")
        err.winerror = 1168
        with patch("keyring.get_password", side_effect=err):
            res = self.mgr._fetch_key_payload("mesa_audio_vault_primary")
        self.assertEqual(res.status, key_vault_manager._PayloadStatus.NOT_FOUND)

        unrelated = RuntimeError("record id 1168001 backend outage")
        with patch("keyring.get_password", side_effect=unrelated):
            res2 = self.mgr._fetch_key_payload("mesa_audio_vault_primary")
        self.assertEqual(res2.status, key_vault_manager._PayloadStatus.ACCESS_ERROR)


class TestCredentialChunkCleanupHardening(unittest.TestCase):
    def test_overwrite_long_to_short_and_shrink_cleans_orphan_chunks(self) -> None:
        kr = _DictKeyring()
        store = ProfileCredentialStore(service_name="TestCredR2", keyring_module=kr)
        acct = store.account_name("cred_abc123", CredentialSlot.LLM)

        # Save 3-chunk secret (~2400 chars)
        long_3 = "A" * 2400
        store.set_account_secret(acct, long_3)
        self.assertEqual(store.get_account_secret(acct), long_3)
        self.assertIn(("TestCredR2", f"{acct}:part2"), kr.store)

        # Shrink to 2-chunk secret (~1500 chars): :part2 must be removed
        long_2 = "B" * 1500
        store.set_account_secret(acct, long_2)
        self.assertEqual(store.get_account_secret(acct), long_2)
        self.assertIn(("TestCredR2", f"{acct}:part0"), kr.store)
        self.assertIn(("TestCredR2", f"{acct}:part1"), kr.store)
        self.assertNotIn(("TestCredR2", f"{acct}:part2"), kr.store)

        # Overwrite with short key: :part0 and :part1 must be removed
        short_key = "short_bedrock_key"
        store.set_account_secret(acct, short_key)
        self.assertEqual(store.get_account_secret(acct), short_key)
        self.assertNotIn(("TestCredR2", f"{acct}:part0"), kr.store)
        self.assertNotIn(("TestCredR2", f"{acct}:part1"), kr.store)

    def test_delete_cleans_orphan_chunks_with_corrupt_marker(self) -> None:
        kr = _DictKeyring()
        store = ProfileCredentialStore(service_name="TestCredR2", keyring_module=kr)
        acct = store.account_name("cred_xyz", CredentialSlot.LLM)
        kr.store[("TestCredR2", acct)] = f"{CHUNKED_SECRET_PREFIX}BAD"
        kr.store[("TestCredR2", f"{acct}:part0")] = "frag0"
        kr.store[("TestCredR2", f"{acct}:part1")] = "frag1"

        store.delete_account_secret(acct)
        self.assertEqual(kr.store, {})

    def test_account_name_rejects_control_chars_and_reserved_suffix(self) -> None:
        with self.assertRaises(ValueError):
            ProfileCredentialStore.account_name("bad\nref")
        with self.assertRaises(ValueError):
            ProfileCredentialStore.account_name("cred_1:part0")


class TestAppLoggerHardening(unittest.TestCase):
    def tearDown(self) -> None:
        app_logger.PrivacySanitizingFilter.clear_registered_secrets()

    def test_user_path_masks_double_backslash_spaces_and_preserves_trailing_text(self) -> None:
        s1 = app_logger.PrivacySanitizingFilter.sanitize_text(
            r"repr='C:\\Users\\DrTanaka\\AppData\\Local\\test'"
        )
        self.assertNotIn("DrTanaka", s1)
        self.assertIn("AppData", s1)

        s2 = app_logger.PrivacySanitizingFilter.sanitize_text(
            'File "C:\\Users\\tanaka" failed to open'
        )
        self.assertNotIn("tanaka", s2)
        self.assertIn('" failed to open', s2)

        s3 = app_logger.PrivacySanitizingFilter.sanitize_text(
            r"Path C:\Users\Taro Tanaka\Documents\note.txt ok"
        )
        self.assertNotIn("Taro Tanaka", s3)
        self.assertIn("Documents", s3)

    def test_url_encoded_bedrock_and_registered_secret_register_unregister(self) -> None:
        raw_absk = "ABSK+token/with=chars123"
        enc_absk = urllib.parse.quote(raw_absk, safe="")
        san_absk = app_logger.PrivacySanitizingFilter.sanitize_text(f"tok={enc_absk}")
        self.assertNotIn("with%3Dchars123", san_absk)
        self.assertIn("ABSK***[MASKED]", san_absk)

        raw_ami = "abc123+xyz/987="
        enc_ami = urllib.parse.quote(raw_ami, safe="")
        app_logger.PrivacySanitizingFilter.register_secret(raw_ami)
        self.assertNotIn(enc_ami, app_logger.PrivacySanitizingFilter.sanitize_text(f"k={enc_ami}"))
        self.assertNotIn(raw_ami, app_logger.PrivacySanitizingFilter.sanitize_text(f"k={raw_ami}"))

        # Unregister MUST also remove the URL-encoded variant from _REGISTERED_SECRETS
        app_logger.PrivacySanitizingFilter.unregister_secret(raw_ami)
        self.assertNotIn(raw_ami, app_logger.PrivacySanitizingFilter._REGISTERED_SECRETS)
        self.assertNotIn(enc_ami, app_logger.PrivacySanitizingFilter._REGISTERED_SECRETS)
        self.assertIn(enc_ami, app_logger.PrivacySanitizingFilter.sanitize_text(f"k={enc_ami}"))

    def test_safe_error_summary_avoids_unit_false_positive_and_logger_handles_none_stderr(self) -> None:
        summary_bytes = app_logger.get_safe_error_summary(RuntimeError("read 404 bytes failed"))
        self.assertNotIn("API Error (404", summary_bytes)

        summary_line = app_logger.get_safe_error_summary(RuntimeError("parse error at line 500"))
        self.assertNotIn("API Error (500", summary_line)

        with tempfile.TemporaryDirectory() as tmp:
            app_paths.set_override_app_data_root(Path(tmp))
            app_paths.set_override_keyring_service_name("TestLoggerR2NoneStderr")
            try:
                with patch.object(sys, "stderr", None):
                    logger = app_logger.setup_logger()
                    self.assertTrue(len(logger.handlers) >= 1)
                for h in list(logger.handlers):
                    h.close()
                    logger.removeHandler(h)
            finally:
                app_paths.set_override_app_data_root(None)
                app_paths.set_override_keyring_service_name(None)


if __name__ == "__main__":
    unittest.main()
