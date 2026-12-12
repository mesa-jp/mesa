"""
Integration Tests for MeSA Phase 4 (Key Management, DPAPI, and Safety Policy Enforcement).
Tests status permission matrix, first-boot initialization order, fail-closed key loss handling,
recording/transmission blocking when keys are invalid, and tamper refusal.
"""

import unittest
from unittest.mock import MagicMock, patch
import os
import json
import tempfile
import shutil

from key_vault_manager import KeyringVaultManager, VaultStatus, DetectionDecision
from config_manager import ConfigManager, ProfileSecurityError, DPAPI_HEADER
from safe_wave_writer import SafeWaveWriter
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
import app_paths


class TestPhase4Integration(unittest.TestCase):
    """Verifies Phase 4 integration and security policies."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.config_dir = os.path.join(self.test_dir, "config")
        self.records_dir = os.path.join(self.test_dir, "records")
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.records_dir, exist_ok=True)
        app_paths._OVERRIDE_APP_DATA_ROOT = app_paths.Path(self.test_dir)

    def tearDown(self):
        app_paths._OVERRIDE_APP_DATA_ROOT = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_status_permissions_matrix(self):
        """Only HEALTHY and RESTORED_FROM_BACKUP permit recording and transmission. All other statuses must be rejected."""
        manager = KeyringVaultManager(service_name="TestPerms")

        # Permitted statuses
        self.assertTrue(manager.is_transmission_permitted(VaultStatus.HEALTHY))
        self.assertTrue(manager.is_transmission_permitted(VaultStatus.RESTORED_FROM_BACKUP))

        # Rejected statuses (Fail-Closed)
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.DEGRADED_BACKUP_FAILED))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.KEY_LOST))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.CREDENTIAL_ACCESS_ERROR))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.KEYRING_BACKEND_FAULT))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.VAULT_INCONSISTENT))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.VAULT_WRITE_FAILED))
        self.assertFalse(manager.is_transmission_permitted(VaultStatus.NOT_FOUND))

    def test_02_first_boot_evaluation_before_config_creation(self):
        """Verifies clean first boot creates keys, sets flag, then ConfigManager creates DPAPI profiles.dat."""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)
        stored_creds = {}

        def mock_set(service, username, password):
            stored_creds[(service, username)] = password

        def mock_get(service, username):
            return stored_creds.get((service, username))

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=mock_set), \
             patch("keyring.get_password", side_effect=mock_get):

            # Step 1: Vault evaluation on clean environment
            vault_mgr = KeyringVaultManager(service_name="TestCleanFirstBoot")
            st, key_info = vault_mgr.initialize_or_load()
            self.assertEqual(st, VaultStatus.NOT_FOUND)

            decision = vault_mgr.evaluate_initial_setup_state(
                config_dir=self.config_dir,
                records_dir=self.records_dir,
                keys_exist=False,
            )
            self.assertEqual(decision, DetectionDecision.INITIAL_CLEAN_SETUP)

            create_st, created_key = vault_mgr.create_new_vault_keys()
            self.assertEqual(create_st, VaultStatus.HEALTHY)
            self.assertIn("hmac_key", created_key)
            self.assertIn("key_id", created_key)

            vault_mgr.set_feature_upgrade_confirmed(self.config_dir)

            # Check that app_settings.json was created with flag
            app_settings_path = os.path.join(self.config_dir, "app_settings.json")
            self.assertTrue(os.path.exists(app_settings_path))
            with open(app_settings_path, "r", encoding="utf-8") as f:
                settings_data = json.load(f)
            self.assertTrue(settings_data["security"]["hmac_vault_initialized"])

            # Step 2: Now ConfigManager initializes profiles.dat
            cm = ConfigManager()
            profiles = cm.load_profiles()
            self.assertTrue(len(profiles) >= 2)
            self.assertTrue(os.path.exists(cm.profiles_path))
            self.assertTrue(cm.profiles_path.endswith("profiles.dat"))

    def test_03_key_loss_prevents_auto_creation_and_fails_closed(self):
        """When hmac_vault_initialized is True in app_settings.json, key absence is KEY_LOST and auto-creation is prohibited."""
        app_settings_path = os.path.join(self.config_dir, "app_settings.json")
        with open(app_settings_path, "w", encoding="utf-8") as f:
            json.dump({"security": {"hmac_vault_initialized": True}}, f)

        vault_mgr = KeyringVaultManager(service_name="TestKeyLost")
        decision = vault_mgr.evaluate_initial_setup_state(
            config_dir=self.config_dir,
            records_dir=self.records_dir,
            keys_exist=False,
        )
        self.assertEqual(decision, DetectionDecision.KEY_LOST)

    def test_04_tampered_audio_never_downgraded_to_unsigned(self):
        """A file with corrupted HMAC or PCM is marked TAMPERED and is NEVER permitted to send as unsigned."""
        key = b"0123456789abcdef0123456789abcdef"
        key_id = b"testkey1"
        validator = AudioProvenanceValidator(active_key=key, active_key_id=key_id)

        # Generate a valid signed audio
        wav_path = os.path.join(self.test_dir, "tamper_test.wav")
        writer = SafeWaveWriter(wav_path)
        writer.write_frames(b"\x10\x00\x20\x00" * 200)
        writer.close(env="TEST", key_info={"hmac_key": key, "key_id": key_id})

        with open(wav_path, "rb") as f:
            raw = bytearray(f.read())

        # Tamper 1 byte in PCM area (byte 60)
        raw[60] ^= 0xFF

        status, details = validator.validate_in_memory(bytes(raw), filename="tamper_test.wav")
        self.assertEqual(status, ProvenanceStatus.TAMPERED)
        self.assertFalse(validator.requires_user_consent(status, current_env="TEST"))

        # Test transmission permission in TEST mode: MUST be rejected, cannot be consented
        permitted = validator.is_transmission_permitted(
            status, current_env="TEST", user_consented=True
        )
        self.assertFalse(permitted)


if __name__ == "__main__":
    unittest.main()
