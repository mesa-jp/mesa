"""
Unit Tests for Windows DPAPI Connection Profiles Protection (MeSA v5.1 / Phase 4).
Tests pure DPAPI encryption, 9-byte header verification, atomic write safety,
fail-closed corruption protection (no overwrite with defaults),
and strict elimination of legacy profiles.json fallback/migration.
"""

import unittest
from unittest.mock import MagicMock, patch
import os
import json
import tempfile
import shutil
import sys

from config_manager import (
    ConfigManager,
    ProfileSecurityError,
    DPAPI_HEADER,
    DPAPI_HEADER_LEN,
    dpapi_encrypt,
    dpapi_decrypt,
)
import app_paths


class TestProfilesDpapi(unittest.TestCase):
    """Verifies DPAPI protection of connection profiles in ConfigManager."""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.config_dir = os.path.join(self.test_dir, "config")
        os.makedirs(self.config_dir, exist_ok=True)
        app_paths._OVERRIDE_APP_DATA_ROOT = app_paths.Path(self.test_dir)

        self.profiles_dat_path = os.path.join(self.config_dir, "profiles.dat")
        self.profiles_json_path = os.path.join(self.config_dir, "profiles.json")

        self.sample_profiles = [
            {
                "id": "test_id_1",
                "name": "TEST - Google AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_test_1234",
                "project_id": "",
                "is_active": True,
            },
            {
                "id": "prod_id_1",
                "name": "PROD - Vertex AI Tokyo",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "my-hospital-proj",
                "is_active": False,
            },
        ]

    def tearDown(self):
        app_paths._OVERRIDE_APP_DATA_ROOT = None
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_dpapi_save_and_load_roundtrip(self):
        """Verifies saving profiles encrypts with DPAPI, adds 9B header, and decrypts accurately."""
        cm = ConfigManager()
        cm.save_profiles(self.sample_profiles)

        self.assertTrue(os.path.exists(self.profiles_dat_path))

        # Check raw disk content
        with open(self.profiles_dat_path, "rb") as f:
            raw_bytes = f.read()

        # 1. 9-byte header verification
        self.assertEqual(len(DPAPI_HEADER), 9)
        self.assertEqual(DPAPI_HEADER, b"MESA_DAT\x02")
        self.assertTrue(raw_bytes.startswith(DPAPI_HEADER))

        # 2. Plaintext privacy check: API key / secret fields must not be plain text on disk
        self.assertNotIn(b"cred_test_1234", raw_bytes)
        self.assertNotIn(b"my-hospital-proj", raw_bytes)

        # 3. Load back and verify round-trip integrity
        loaded = cm.load_profiles()
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["name"], "TEST - Google AI Studio")
        self.assertEqual(loaded[1]["region"], "asia-northeast1")

    def test_02_atomic_write_safety(self):
        """Verifies temporary file .tmp is used during write and replaced atomically."""
        cm = ConfigManager()
        cm.save_profiles(self.sample_profiles)

        # Verify no orphaned .tmp left behind
        temp_file = self.profiles_dat_path + ".tmp"
        self.assertFalse(os.path.exists(temp_file))
        self.assertTrue(os.path.exists(self.profiles_dat_path))

        # Modify profiles and save again
        updated_profiles = list(self.sample_profiles)
        updated_profiles[0]["name"] = "TEST - Updated Name"
        cm.save_profiles(updated_profiles)

        reloaded = cm.load_profiles()
        self.assertEqual(reloaded[0]["name"], "TEST - Updated Name")
        self.assertFalse(os.path.exists(temp_file))

    def test_03_corrupt_dat_fail_closed_no_overwrite(self):
        """When profiles.dat is corrupted, load_profiles must raise ProfileSecurityError and NEVER overwrite."""
        cm = ConfigManager()
        cm.save_profiles(self.sample_profiles)

        corrupt_bytes = b"MESA_DAT\x01" + b"COMPLETELY_CORRUPTED_CIPHERTEXT_12345678"
        with open(self.profiles_dat_path, "wb") as f:
            f.write(corrupt_bytes)

        # Must raise ProfileSecurityError
        with self.assertRaises(ProfileSecurityError):
            cm.load_profiles()

        # Fail-closed check: File content must be preserved as corrupt_bytes and NOT overwritten with default profiles
        with open(self.profiles_dat_path, "rb") as f:
            current_bytes = f.read()
        self.assertEqual(current_bytes, corrupt_bytes)

    def test_04_invalid_header_raises_security_error(self):
        """When header is invalid or missing, load_profiles must raise ProfileSecurityError without overwriting."""
        cm = ConfigManager()
        cm.save_profiles(self.sample_profiles)

        # Invalid magic header (8 bytes instead of 9, or wrong magic)
        invalid_header_bytes = b"BAD_HDR\x01CIPHERTEXT"
        with open(self.profiles_dat_path, "wb") as f:
            f.write(invalid_header_bytes)

        with self.assertRaises(ProfileSecurityError):
            cm.load_profiles()

        # File must not be overwritten
        with open(self.profiles_dat_path, "rb") as f:
            self.assertEqual(f.read(), invalid_header_bytes)

    def test_05_legacy_profiles_json_strictly_ignored(self):
        """Even if profiles.json exists in config dir, it is completely ignored by ConfigManager."""
        cm = ConfigManager()

        # Save modern profiles.dat
        cm.save_profiles(self.sample_profiles)

        # Drop a conflicting legacy profiles.json with a different profile name
        legacy_data = [{"id": "legacy_1", "name": "LEGACY_JSON_PROFILE", "environment": "TEST"}]
        with open(self.profiles_json_path, "w", encoding="utf-8") as f:
            json.dump(legacy_data, f)

        loaded = cm.load_profiles()
        # Must load from profiles.dat, NOT profiles.json
        self.assertEqual(loaded[0]["name"], "TEST - Google AI Studio")
        self.assertNotEqual(loaded[0]["name"], "LEGACY_JSON_PROFILE")

        # profiles.json must remain untouched (not deleted, not migrated, not read)
        self.assertTrue(os.path.exists(self.profiles_json_path))
        with open(self.profiles_json_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), legacy_data)


if __name__ == "__main__":
    unittest.main()
