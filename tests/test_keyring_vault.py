"""
Unit Tests for Keyring Vault Manager (MeSA v5.1).
Tests Windows Credential Manager interaction via keyring, backend validation,
primary/backup dual-key lifecycle, read-back verification, error classification,
and schema version protection.

All tests operate in strict isolation using mocks and dummy keys.
NO real credentials in Windows Credential Manager are touched.
"""

import unittest
from unittest.mock import MagicMock, patch
import json
import secrets
import hashlib

try:
    from key_vault_manager import (
        KeyringVaultManager,
        SecurityBackendError,
        VaultStatus,
        _PayloadStatus,
        PRIMARY_KEY_USERNAME,
        BACKUP_KEY_USERNAME,
    )
    HAS_KEY_VAULT = True
except ImportError:
    HAS_KEY_VAULT = False

from version import VAULT_SCHEMA_VERSION


class TestKeyringVaultLifecycle(unittest.TestCase):
    """Verifies KeyringVaultManager behaviors against the v5.1 specification."""

    def setUp(self):
        self.mock_keyring = MagicMock()
        self.service_name = "MedicalSOAPAssistant_Test"
        self.dummy_key = secrets.token_bytes(32)
        self.dummy_key_hex = self.dummy_key.hex()
        self.dummy_key_id = hashlib.sha256(self.dummy_key).hexdigest()[:16]

    def test_01_backend_type_verification(self):
        """Rejects non-WinVaultKeyring backends with SecurityBackendError."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        invalid_backend = MagicMock()
        invalid_backend.__class__.__name__ = "InsecureMemoryKeyring"

        with patch("keyring.get_keyring", return_value=invalid_backend):
            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()
            self.assertEqual(status, VaultStatus.KEYRING_BACKEND_FAULT)
            self.assertIsNone(key_info)

    def test_02_write_and_readback_verification(self):
        """Verifies primary and backup dual storage with immediate read-back verification."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        stored_credentials = {}

        def mock_set(service, username, password):
            stored_credentials[(service, username)] = password

        def mock_get(service, username):
            return stored_credentials.get((service, username))

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=mock_set), \
             patch("keyring.get_password", side_effect=mock_get):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.create_new_vault_keys()

            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertIsNotNone(key_info)
            self.assertIn("key_id", key_info)
            self.assertIn("hmac_key", key_info)

            # Check both entries exist in storage
            self.assertIn((self.service_name, "mesa_audio_vault_primary"), stored_credentials)
            self.assertIn((self.service_name, "mesa_audio_vault_backup"), stored_credentials)

            # Check payloads are identical valid JSON
            prim = json.loads(stored_credentials[(self.service_name, "mesa_audio_vault_primary")])
            bak = json.loads(stored_credentials[(self.service_name, "mesa_audio_vault_backup")])
            self.assertEqual(prim["key_id"], bak["key_id"])
            self.assertEqual(prim["hmac_key"], bak["hmac_key"])
            self.assertEqual(prim["version"], VAULT_SCHEMA_VERSION)

    def test_03_credential_access_error_forbids_auto_recovery_and_overwriting(self):
        """OS/API access error halts operation and strictly forbids auto-recovery or auto-generation."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        def mock_get_error(service, username):
            raise OSError("WinError -2147024891: Access is denied")

        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=mock_get_error), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.CREDENTIAL_ACCESS_ERROR)
            self.assertIsNone(key_info)
            # Must NOT attempt to overwrite or generate new keys!
            mock_set.assert_not_called()

    def test_04_primary_not_found_or_corrupt_triggers_backup_restoration(self):
        """When primary is NOT_FOUND or corrupt, and backup is healthy, restores primary."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({
            "version": 1,
            "key_id": self.dummy_key_id,
            "hmac_key": self.dummy_key_hex,
            "created_at": 1729468800000,
        })

        stored = {
            (self.service_name, "mesa_audio_vault_primary"): None,  # Not found
            (self.service_name, "mesa_audio_vault_backup"): healthy_payload,
        }

        def mock_set(service, username, password):
            stored[(service, username)] = password

        def mock_get(service, username):
            return stored.get((service, username))

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=mock_get), \
             patch("keyring.set_password", side_effect=mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.RESTORED_FROM_BACKUP)
            self.assertIsNotNone(key_info)
            self.assertEqual(key_info["key_id"], self.dummy_key_id)
            # Primary should have been restored
            self.assertEqual(stored[(self.service_name, "mesa_audio_vault_primary")], healthy_payload)

    def test_05_vault_inconsistent_blocks_transmission(self):
        """When primary and backup differ in key_id or content, enters VAULT_INCONSISTENT."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        prim_payload = json.dumps({
            "version": 1,
            "key_id": "1111222233334444",
            "hmac_key": "aaaa" * 16,
            "created_at": 1729468800000,
        })
        bak_payload = json.dumps({
            "version": 1,
            "key_id": "5555666677778888",  # Inconsistent!
            "hmac_key": "bbbb" * 16,
            "created_at": 1729468900000,
        })

        stored = {
            (self.service_name, "mesa_audio_vault_primary"): prim_payload,
            (self.service_name, "mesa_audio_vault_backup"): bak_payload,
        }

        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.VAULT_INCONSISTENT)
            self.assertIsNone(key_info)
            mock_set.assert_not_called()

    def test_06_degraded_backup_failed_maintains_transmission_if_primary_healthy(self):
        """When primary write succeeds but backup read-back fails, enters DEGRADED_BACKUP_FAILED where transmission is rejected (Fail-Closed)."""
        if not HAS_KEY_VAULT:
            raise unittest.SkipTest("実装待ち: key_vault_manager モジュール未作成")

        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        stored = {}

        def mock_set(service, username, password):
            if username == "mesa_audio_vault_backup":
                return  # silently fail or don't store
            stored[(service, username)] = password

        def mock_get(service, username):
            return stored.get((service, username))

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.set_password", side_effect=mock_set), \
             patch("keyring.get_password", side_effect=mock_get):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.create_new_vault_keys()

            self.assertEqual(status, VaultStatus.DEGRADED_BACKUP_FAILED)
            self.assertIsNotNone(key_info)
            self.assertFalse(manager.is_transmission_permitted(status))

    # --- 新規追加テスト: ペイロード判定 ---

    def test_07_payload_inspection_valid_v1(self):
        """version 1 の正常ペイロードが VALID と判定され、辞書が正しく抽出されること。"""
        valid_json = json.dumps({
            "version": 1,
            "key_id": "0123456789abcdef",
            "hmac_key": "0123456789abcdef" * 4,
            "created_at": 1729468800000,
        })
        res = KeyringVaultManager._inspect_payload_string(valid_json)
        self.assertEqual(res.status, _PayloadStatus.VALID)
        self.assertIsNotNone(res.key_info)
        self.assertEqual(res.key_info["key_id"], "0123456789abcdef")

    def test_08_payload_inspection_unsupported_integer_versions(self):
        """version 2, 0, -1 等の未対応整数バージョンが UNSUPPORTED_SCHEMA と判定されること。"""
        for v in [2, 3, 0, -1, 99]:
            payload = json.dumps({
                "version": v,
                "key_id": "0123456789abcdef",
                "hmac_key": "0123456789abcdef" * 4,
            })
            res = KeyringVaultManager._inspect_payload_string(payload)
            self.assertEqual(res.status, _PayloadStatus.UNSUPPORTED_SCHEMA, f"Failed for version {v}")

    def test_09_payload_inspection_corrupt_version_types(self):
        """Boolean (True/False), 浮動小数点数 (1.0), 文字列 ('1') の version が CORRUPT と判定されること。"""
        # bool は int のサブクラスだが、厳密な type(v) is int で CORRUPT に分類される
        for invalid_v in [True, False, 1.0, 2.5, "1", "2", [1], {"v": 1}]:
            payload = json.dumps({
                "version": invalid_v,
                "key_id": "0123456789abcdef",
                "hmac_key": "0123456789abcdef" * 4,
            })
            res = KeyringVaultManager._inspect_payload_string(payload)
            self.assertEqual(res.status, _PayloadStatus.CORRUPT, f"Failed for version {invalid_v}")

    def test_10_payload_inspection_missing_version_and_syntax_error(self):
        """version 欠落、JSON構文不正、ルート非辞書が CORRUPT と判定されること。"""
        # version欠落
        no_ver = json.dumps({"key_id": "0123456789abcdef", "hmac_key": "a" * 64})
        self.assertEqual(KeyringVaultManager._inspect_payload_string(no_ver).status, _PayloadStatus.CORRUPT)

        # 構文不正
        self.assertEqual(KeyringVaultManager._inspect_payload_string("{not valid json").status, _PayloadStatus.CORRUPT)

        # ルートがリスト
        list_root = json.dumps([{"version": 1}])
        self.assertEqual(KeyringVaultManager._inspect_payload_string(list_root).status, _PayloadStatus.CORRUPT)

    def test_11_payload_inspection_corrupt_hex_fields(self):
        """key_id (16文字Hex) または hmac_key (64文字Hex) の形式不正が CORRUPT と判定されること。"""
        # key_id が短すぎる
        bad_id = json.dumps({"version": 1, "key_id": "1234", "hmac_key": "a" * 64})
        self.assertEqual(KeyringVaultManager._inspect_payload_string(bad_id).status, _PayloadStatus.CORRUPT)

        # key_id に非16進文字
        bad_id_char = json.dumps({"version": 1, "key_id": "0123456789abcdeg", "hmac_key": "a" * 64})
        self.assertEqual(KeyringVaultManager._inspect_payload_string(bad_id_char).status, _PayloadStatus.CORRUPT)

        # hmac_key が短すぎる
        bad_hmac = json.dumps({"version": 1, "key_id": "0123456789abcdef", "hmac_key": "a" * 63})
        self.assertEqual(KeyringVaultManager._inspect_payload_string(bad_hmac).status, _PayloadStatus.CORRUPT)

    # --- 新規追加テスト: 片系修復 ---

    def test_12_repair_backup_from_healthy_primary_when_backup_not_found(self):
        """主鍵正常・副鍵不在時、主鍵から副鍵が修復され HEALTHY となること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({
            "version": 1,
            "key_id": self.dummy_key_id,
            "hmac_key": self.dummy_key_hex,
            "created_at": 1729468800000,
        })
        stored = {
            (self.service_name, "mesa_audio_vault_primary"): healthy_payload,
            (self.service_name, "mesa_audio_vault_backup"): None,
        }

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertTrue(manager.is_transmission_permitted(status))
            self.assertEqual(key_info["key_id"], self.dummy_key_id)
            self.assertEqual(stored[(self.service_name, "mesa_audio_vault_backup")], healthy_payload)

    def test_13_repair_backup_from_healthy_primary_when_backup_corrupt(self):
        """主鍵正常・副鍵破損時、主鍵から副鍵が上書き修復され HEALTHY となること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({
            "version": 1,
            "key_id": self.dummy_key_id,
            "hmac_key": self.dummy_key_hex,
            "created_at": 1729468800000,
        })
        stored = {
            (self.service_name, "mesa_audio_vault_primary"): healthy_payload,
            (self.service_name, "mesa_audio_vault_backup"): "corrupted_garbage_data",
        }

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.HEALTHY)
            self.assertTrue(manager.is_transmission_permitted(status))
            self.assertEqual(stored[(self.service_name, "mesa_audio_vault_backup")], healthy_payload)

    def test_14_repair_primary_from_healthy_backup_when_primary_corrupt(self):
        """主鍵破損・副鍵正常時、副鍵から主鍵が上書き修復され RESTORED_FROM_BACKUP となること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({
            "version": 1,
            "key_id": self.dummy_key_id,
            "hmac_key": self.dummy_key_hex,
            "created_at": 1729468800000,
        })
        stored = {
            (self.service_name, "mesa_audio_vault_primary"): "{corrupt: true",
            (self.service_name, "mesa_audio_vault_backup"): healthy_payload,
        }

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", side_effect=lambda s, u, p: stored.update({(s, u): p})):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.RESTORED_FROM_BACKUP)
            self.assertTrue(manager.is_transmission_permitted(status))
            self.assertEqual(stored[(self.service_name, "mesa_audio_vault_primary")], healthy_payload)

    def test_15_repair_failure_preserves_healthy_key_and_blocks_transmission(self):
        """片系修復の書き込み・読み戻しに失敗した場合、正常側の鍵は保持され、利用は禁止されること。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({
            "version": 1,
            "key_id": self.dummy_key_id,
            "hmac_key": self.dummy_key_hex,
            "created_at": 1729468800000,
        })
        stored = {
            (self.service_name, "mesa_audio_vault_primary"): None,
            (self.service_name, "mesa_audio_vault_backup"): healthy_payload,
        }

        # 主鍵への書き込み時に例外発生をシミュレート
        def mock_set_fail(service, username, password):
            raise OSError("Credential manager write failed")

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", side_effect=mock_set_fail):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.VAULT_WRITE_FAILED)
            self.assertFalse(manager.is_transmission_permitted(status))
            # 正常だった副鍵は破壊されずそのまま維持されていること
            self.assertEqual(stored[(self.service_name, "mesa_audio_vault_backup")], healthy_payload)

    # --- 新規追加テスト: 異常状態の厳格分離 ---

    def test_16_both_corrupt_halts_vault_corrupt_no_auto_reissue(self):
        """両系破損時、VAULT_CORRUPT として安全停止し、自動再発行や書き込みを一切行わないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        stored = {
            (self.service_name, "mesa_audio_vault_primary"): "corrupt_data_1",
            (self.service_name, "mesa_audio_vault_backup"): "corrupt_data_2",
        }
        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.VAULT_CORRUPT)
            self.assertFalse(manager.is_transmission_permitted(status))
            mock_set.assert_not_called()

    def test_17_corrupt_and_not_found_halts_vault_corrupt_not_key_lost(self):
        """片系不在・片系破損時、VAULT_CORRUPT として安全停止し、KEY_LOST や NOT_FOUND と混同しないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        # パターン1: 主鍵不在、副鍵破損
        stored1 = {
            (self.service_name, "mesa_audio_vault_primary"): None,
            (self.service_name, "mesa_audio_vault_backup"): "corrupt_data",
        }
        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored1.get((s, u))):
            m1 = KeyringVaultManager(service_name=self.service_name)
            st1, _ = m1.initialize_or_load()
            self.assertEqual(st1, VaultStatus.VAULT_CORRUPT)

        # パターン2: 主鍵破損、副鍵不在
        stored2 = {
            (self.service_name, "mesa_audio_vault_primary"): "corrupt_data",
            (self.service_name, "mesa_audio_vault_backup"): None,
        }
        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored2.get((s, u))):
            m2 = KeyringVaultManager(service_name=self.service_name)
            st2, _ = m2.initialize_or_load()
            self.assertEqual(st2, VaultStatus.VAULT_CORRUPT)

    def test_18_unsupported_schema_halts_and_prevents_overwrite(self):
        """未対応スキーマ (version: 2) が主鍵に存在する場合、UNSUPPORTED_SCHEMA で停止し副鍵への上書きを行わないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        future_payload = json.dumps({
            "version": 2,
            "key_id": "0123456789abcdef",
            "hmac_key": "a" * 64,
        })
        healthy_v1_payload = json.dumps({
            "version": 1,
            "key_id": "0123456789abcdef",
            "hmac_key": "a" * 64,
        })
        stored = {
            (self.service_name, "mesa_audio_vault_primary"): future_payload,
            (self.service_name, "mesa_audio_vault_backup"): healthy_v1_payload,
        }
        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.UNSUPPORTED_SCHEMA)
            self.assertFalse(manager.is_transmission_permitted(status))
            # 将来バージョンの鍵を上書き・破壊してはいけない
            mock_set.assert_not_called()

    def test_19_unsupported_schema_on_backup_halts_and_prevents_overwrite(self):
        """未対応スキーマ (version: 2) が副鍵に存在する場合、UNSUPPORTED_SCHEMA で停止し主鍵からの修復を行わないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_v1 = json.dumps({"version": 1, "key_id": "0123456789abcdef", "hmac_key": "a" * 64})
        future_v2 = json.dumps({"version": 2, "key_id": "0123456789abcdef", "hmac_key": "a" * 64})

        stored = {
            (self.service_name, "mesa_audio_vault_primary"): healthy_v1,
            (self.service_name, "mesa_audio_vault_backup"): future_v2,
        }
        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=lambda s, u: stored.get((s, u))), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.UNSUPPORTED_SCHEMA)
            self.assertFalse(manager.is_transmission_permitted(status))
            mock_set.assert_not_called()

    def test_20_access_error_on_either_side_halts_without_repair(self):
        """片系でもアクセス例外 (ACCESS_ERROR) があれば CREDENTIAL_ACCESS_ERROR で停止し、他方が正常でも修復しないこと。"""
        from keyring.backends.Windows import WinVaultKeyring
        valid_backend = MagicMock(spec=WinVaultKeyring)

        healthy_payload = json.dumps({"version": 1, "key_id": "0123456789abcdef", "hmac_key": "a" * 64})

        def mock_get(service, username):
            if username == "mesa_audio_vault_primary":
                return healthy_payload
            raise OSError("WinError -2147024891: Access is denied")

        mock_set = MagicMock()

        with patch("keyring.get_keyring", return_value=valid_backend), \
             patch("keyring.get_password", side_effect=mock_get), \
             patch("keyring.set_password", mock_set):

            manager = KeyringVaultManager(service_name=self.service_name)
            status, key_info = manager.initialize_or_load()

            self.assertEqual(status, VaultStatus.CREDENTIAL_ACCESS_ERROR)
            self.assertFalse(manager.is_transmission_permitted(status))
            mock_set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
