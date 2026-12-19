"""
Unit tests for unpack_and_verify_profiles_payload (ISSUE-A03).
Verifies in-memory decryption and validation without file I/O or quarantine side-effects.
"""

import json
import unittest
from unittest.mock import patch

from config_manager import (
    DPAPI_HEADER,
    CURRENT_PROFILES_VERSION,
    ProfilesStatus,
    dpapi_encrypt,
    unpack_and_verify_profiles_payload,
)


class TestUnpackProfilesPayload(unittest.TestCase):
    def setUp(self):
        self.valid_profiles = [
            {
                "id": "p_test",
                "name": "TEST AI Studio",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "ref_1",
                "project_id": "",
                "is_active": False,
                "api_verification_status": "verified",
            },
            {
                "id": "p_prod",
                "name": "PRODUCTION Vertex AI",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "my-project",
                "is_active": False,
                "api_verification_status": "verified",
            },
        ]

    def test_01_valid_payload(self):
        """1. VALID: 正常な暗号化ペイロードが正常に復号・検証されること"""
        json_bytes = json.dumps(self.valid_profiles).encode("utf-8")
        payload = DPAPI_HEADER + dpapi_encrypt(json_bytes)

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.VALID)
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["id"], "p_test")
        self.assertEqual(data[1]["id"], "p_prod")
        self.assertEqual(details, {})

    def test_02_legacy_valid_payload(self):
        """2. LEGACY_VALID: 旧形式プロファイルが LEGACY_VALID として復号されること"""
        legacy = [
            {
                "id": "p_old_1",
                "name": "Old TEST",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-2.5-flash",
                "region": "",
                # api_verification_status と auth_type が欠落
                "credential_ref": "ref_old",
                "project_id": "",
                "is_active": False,
            }
        ]
        json_bytes = json.dumps(legacy).encode("utf-8")
        payload = DPAPI_HEADER + dpapi_encrypt(json_bytes)

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.LEGACY_VALID)
        self.assertEqual(len(data), 1)
        self.assertEqual(details, {})

    def test_03_corrupt_short_header(self):
        """3. CORRUPT: 9バイト未満のヘッダ不完全データが CORRUPT と判定されること"""
        short_bytes = b"MESA_DAT"  # 8バイト (< 9)
        data, status, details = unpack_and_verify_profiles_payload(short_bytes)

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertEqual(data, [])
        self.assertEqual(details, {"error": "ファイルサイズ不足（ヘッダ不完全）"})

    def test_04_corrupt_bad_magic(self):
        """4. CORRUPT: マジックヘッダ不正が CORRUPT と判定されること"""
        bad_magic = b"INVALID_\x01SOME_CIPHERTEXT"
        data, status, details = unpack_and_verify_profiles_payload(bad_magic)

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertEqual(data, [])
        self.assertEqual(details, {"error": "DPAPI マジックヘッダ不正または破損"})

    def test_05_corrupt_json_syntax_error(self):
        """5. CORRUPT: 復号後のJSON解析エラーが CORRUPT と判定されること"""
        bad_json = b"THIS IS NOT VALID JSON"
        payload = DPAPI_HEADER + dpapi_encrypt(bad_json)

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertEqual(data, [])
        self.assertIn("復号後のJSON解析エラー", details["error"])

    def test_06_corrupt_non_list_root(self):
        """6. CORRUPT: JSONルートがリストでない場合 CORRUPT と判定されること"""
        obj_bytes = json.dumps({"single": "object"}).encode("utf-8")
        payload = DPAPI_HEADER + dpapi_encrypt(obj_bytes)

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertEqual(data, [])
        self.assertEqual(details, {"error": "JSONルートがリスト形式ではありません"})

    def test_07_corrupt_non_dict_element(self):
        """7. CORRUPT: リスト内に非辞書要素が含まれる場合 CORRUPT と判定されること"""
        invalid_list = ["string_instead_of_dict", 123]
        payload = DPAPI_HEADER + dpapi_encrypt(json.dumps(invalid_list).encode("utf-8"))

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertEqual(data, [])
        self.assertEqual(details, {"error": "リスト内に不正なエントリが含まれています"})

    def test_08_decrypt_error(self):
        """8. DECRYPT_ERROR: DPAPI復号失敗時に DECRYPT_ERROR と is_decrypt_error: True が返ること"""
        fake_cipher = DPAPI_HEADER + b"FAKE_CIPHERTEXT_FOR_DPAPI"

        with patch("config_manager.dpapi_decrypt", side_effect=Exception("CryptUnprotectData failed: Access denied")):
            data, status, details = unpack_and_verify_profiles_payload(fake_cipher)

        self.assertEqual(status, ProfilesStatus.DECRYPT_ERROR)
        self.assertEqual(data, [])
        self.assertTrue(details.get("is_decrypt_error"))
        self.assertIn("DPAPI 復号に失敗しました", details["error"])

    def test_09_unsupported_version(self):
        """9. UNSUPPORTED_VERSION: 未対応バージョンが検知され、backup_path: None が返ること"""
        v3_payload = b"MESA_DAT\x03FUTURE_VERSION_PAYLOAD"

        with patch("config_manager.dpapi_decrypt") as mock_decrypt:
            data, status, details = unpack_and_verify_profiles_payload(v3_payload)
            # 未対応バージョン時は DPAPI 復号を試みないこと
            mock_decrypt.assert_not_called()

        self.assertEqual(status, ProfilesStatus.UNSUPPORTED_VERSION)
        self.assertEqual(data, [])
        self.assertEqual(details["version"], 3)
        self.assertIsNone(details["backup_path"])
        self.assertIn("未対応のプロファイル設定バージョンです", details["error"])
        self.assertIn("https://mesa-jp.github.io/", details["error"])

    def test_10_region_violation_returns_parsed_data(self):
        """10. REGION_VIOLATION: 国内外リージョン指定時、REGION_VIOLATION とパース済みデータが返ること"""
        invalid_prod = [
            {
                "id": "p_invalid_reg",
                "name": "Invalid PROD US",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "region": "us-central1",  # 国内外
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "us-proj",
                "is_active": False,
                "api_verification_status": "verified",
            }
        ]
        payload = DPAPI_HEADER + dpapi_encrypt(json.dumps(invalid_prod).encode("utf-8"))

        data, status, details = unpack_and_verify_profiles_payload(payload)

        self.assertEqual(status, ProfilesStatus.REGION_VIOLATION)
        # REGION_VIOLATION では空リストではなくパース済みデータが返ること
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["id"], "p_invalid_reg")
        self.assertEqual(len(details["invalid_profiles"]), 1)
        self.assertEqual(details["invalid_profiles"][0]["region"], "us-central1")
        self.assertIn("PRODUCTION環境で国内(東京/大阪)以外のRegionが指定されています", details["message"])

    def test_11_no_file_io_or_quarantine_side_effects(self):
        """11. 共通関数自体がファイルI/Oや退避ファイル生成の副作用を一切実行しないこと"""
        bad_magic = b"INVALID_\x01PAYLOAD"

        with patch("builtins.open") as mock_open:
            data, status, details = unpack_and_verify_profiles_payload(bad_magic)
            self.assertEqual(status, ProfilesStatus.CORRUPT)
            # ファイルオープンが一度も呼ばれないこと
            mock_open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
