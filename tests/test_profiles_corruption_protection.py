"""
MeSA Phase 3 - ISSUE-B01 Automated Test Suite
profiles.dat 破損検出・DPAPI復号失敗区別・コピー退避・Fail-Closed検証 (B01-01 〜 B01-20)
"""

import os
import json
import time
import shutil
import hashlib
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from config_manager import (
    ConfigManager,
    ProfilesStatus,
    ProfilesCorruptionError,
    ProfileSecurityError,
    DPAPI_HEADER,
    DPAPI_HEADER_LEN,
    dpapi_encrypt,
    dpapi_decrypt,
)


class TestProfilesCorruptionProtection(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_test_b01_")
        self.app_dir = os.path.join(self.test_dir, "app_data")
        self.config_dir = os.path.join(self.app_dir, "config")
        self.records_dir = os.path.join(self.app_dir, "records")
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.records_dir, exist_ok=True)

        self.patcher_app_dir = patch("app_paths.get_app_data_root", return_value=self.app_dir)
        self.patcher_cfg_dir = patch("app_paths.get_config_dir", return_value=self.config_dir)
        self.patcher_rec_dir = patch("app_paths.get_records_dir", return_value=self.records_dir)
        self.patcher_profiles = patch("app_paths.get_profiles_path", return_value=os.path.join(self.config_dir, "profiles.dat"))
        self.patcher_prompt = patch("app_paths.get_prompt_path", return_value=os.path.join(self.config_dir, "soap_instructions.txt"))
        self.patcher_soap = patch("app_paths.get_soap_instructions_path", return_value=os.path.join(self.config_dir, "soap_instructions.txt"))
        self.patcher_legacy_prompt = patch("app_paths.get_legacy_prompt_path", return_value=os.path.join(self.config_dir, "system_prompt.txt"))
        self.patcher_dict = patch("app_paths.get_dict_path", return_value=os.path.join(self.config_dir, "medical_dictionary.json"))
        self.patcher_settings = patch("app_paths.get_app_settings_path", return_value=os.path.join(self.config_dir, "app_settings.json"))

        self.patcher_app_dir.start()
        self.patcher_cfg_dir.start()
        self.patcher_rec_dir.start()
        self.patcher_profiles.start()
        self.patcher_prompt.start()
        self.patcher_soap.start()
        self.patcher_legacy_prompt.start()
        self.patcher_dict.start()
        self.patcher_settings.start()

        self.profiles_path = os.path.join(self.config_dir, "profiles.dat")

    def tearDown(self):
        patch.stopall()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _write_encrypted_profiles(self, profiles_list: list) -> bytes:
        """Helper to write DPAPI encrypted profiles.dat"""
        json_bytes = json.dumps(profiles_list, indent=2, ensure_ascii=False).encode("utf-8")
        encrypted = dpapi_encrypt(json_bytes)
        payload = DPAPI_HEADER + encrypted
        with open(self.profiles_path, "wb") as f:
            f.write(payload)
        return payload

    # ------------------------------------------------------------------
    # B01-01: profiles.dat非存在 -> 初回起動として従来どおり処理
    # ------------------------------------------------------------------
    def test_b01_01_not_found(self):
        if os.path.exists(self.profiles_path):
            os.remove(self.profiles_path)

        cm = ConfigManager()
        # 直接 load_profiles_with_status を呼ぶ（_initialize_defaults前）
        if os.path.exists(self.profiles_path):
            os.remove(self.profiles_path)

        data, status, details = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.NOT_FOUND)
        self.assertEqual(data, [])
        self.assertEqual(details, {})
        self.assertTrue(cm.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-02: 正常なprofiles.dat -> 正常復号・読み込み
    # ------------------------------------------------------------------
    def test_b01_02_valid(self):
        valid_profiles = [
            {
                "id": "p_test",
                "name": "TEST Profile",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "ref_123",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            },
            {
                "id": "p_prod",
                "name": "PROD Profile",
                "environment": "PRODUCTION",
                "provider": "vertex_ai",
                "model": "gemini-3.5-flash",
                "region": "asia-northeast1",
                "auth_type": "adc",
                "credential_ref": "",
                "project_id": "proj_123",
                "is_active": False,
                "api_verification_status": "verified",
            },
        ]
        self._write_encrypted_profiles(valid_profiles)

        cm = ConfigManager()
        data, status, details = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.VALID)
        self.assertEqual(status, "ok")
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["id"], "p_test")
        self.assertEqual(data[1]["region"], "asia-northeast1")
        self.assertTrue(cm.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-03: 正常な旧形式プロファイル -> 既存互換性を維持 (LEGACY_VALID)
    # ------------------------------------------------------------------
    def test_b01_03_legacy_valid(self):
        legacy_profiles = [
            {
                "id": "p_legacy_test",
                "name": "Legacy Test",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "project_id": "",
                "is_active": True,
                # auth_type, api_verification_status なし
            }
        ]
        self._write_encrypted_profiles(legacy_profiles)

        cm = ConfigManager()
        data, status, details = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.LEGACY_VALID)
        self.assertEqual(len(data), 1)
        self.assertTrue(cm.is_profiles_save_permitted())

        # 通常保存も可能
        cm.save_profiles(data)
        self.assertEqual(cm.get_profiles_status(), ProfilesStatus.VALID)

    # ------------------------------------------------------------------
    # B01-04: 明確なファイル破損 (9バイト未満、ヘッダ不正) -> CORRUPT判定
    # ------------------------------------------------------------------
    def test_b01_04_corrupt_header_or_short(self):
        # 1. 9バイト未満
        with open(self.profiles_path, "wb") as f:
            f.write(b"SHORT")

        cm = ConfigManager()
        data, status, details = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertIsNotNone(details.get("backup_path"))
        self.assertTrue(os.path.exists(details["backup_path"]))
        self.assertFalse(cm.is_profiles_save_permitted())

        # 2. ヘッダ不正 (9バイト以上だがマジック不一致)
        with open(self.profiles_path, "wb") as f:
            f.write(b"BADHEADER_SOME_GARBAGE_DATA_HERE")

        cm2 = ConfigManager()
        data2, status2, details2 = cm2.load_profiles_with_status()
        self.assertEqual(status2, ProfilesStatus.CORRUPT)
        self.assertFalse(cm2.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-05: 復号後のJSON構造破損 -> CORRUPT判定
    # ------------------------------------------------------------------
    def test_b01_05_corrupt_json_payload(self):
        # 1. JSON構文エラー
        broken_json = b"NOT_A_JSON_STRING{{{}"
        enc = dpapi_encrypt(broken_json)
        with open(self.profiles_path, "wb") as f:
            f.write(DPAPI_HEADER + enc)

        cm = ConfigManager()
        data, status, details = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertFalse(cm.is_profiles_save_permitted())
        self.assertIsNotNone(details.get("backup_path"))

        # 2. JSONルートが非リスト (辞書等)
        enc_dict = dpapi_encrypt(json.dumps({"not": "a list"}).encode("utf-8"))
        with open(self.profiles_path, "wb") as f:
            f.write(DPAPI_HEADER + enc_dict)

        cm2 = ConfigManager()
        data2, status2, details2 = cm2.load_profiles_with_status()
        self.assertEqual(status2, ProfilesStatus.CORRUPT)
        self.assertFalse(cm2.is_profiles_save_permitted())

        # 3. リスト内の要素が辞書でない
        enc_invalid_list = dpapi_encrypt(json.dumps(["string_item"]).encode("utf-8"))
        with open(self.profiles_path, "wb") as f:
            f.write(DPAPI_HEADER + enc_invalid_list)

        cm3 = ConfigManager()
        data3, status3, details3 = cm3.load_profiles_with_status()
        self.assertEqual(status3, ProfilesStatus.CORRUPT)
        self.assertFalse(cm3.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-06: DPAPI復号失敗 -> DECRYPT_ERROR判定 (CORRUPTと区別)
    # ------------------------------------------------------------------
    def test_b01_06_decrypt_error_distinction(self):
        # ヘッダは正常だが、DPAPI復号時にWinError/Exception発生（別ユーザー・環境等）
        fake_cipher = b"CIPHERTEXT_REQUIRING_ANOTHER_USER_DPAPI_KEY"
        payload = DPAPI_HEADER + fake_cipher
        with open(self.profiles_path, "wb") as f:
            f.write(payload)

        cm = ConfigManager()
        with patch("config_manager.dpapi_decrypt", side_effect=Exception("CryptUnprotectData failed: WinError 87")):
            data, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.DECRYPT_ERROR)
        self.assertEqual(status, "decrypt_error")
        self.assertNotEqual(status, ProfilesStatus.CORRUPT)  # CORRUPTと断定しない
        self.assertTrue(details.get("is_decrypt_error"))
        self.assertIsNotNone(details.get("backup_path"))
        self.assertIn("unverifiable", os.path.basename(details["backup_path"]))
        self.assertFalse(cm.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-07: 読み込み時PermissionError / OSError -> IO_ERROR
    # ------------------------------------------------------------------
    def test_b01_07_io_error(self):
        # profiles.dat を作成
        with open(self.profiles_path, "wb") as f:
            f.write(b"MESA_DAT\x01SOME_DATA")

        cm = ConfigManager()
        with patch("builtins.open", side_effect=PermissionError("Permission denied: profiles.dat")):
            data, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.IO_ERROR)
        self.assertEqual(details.get("type"), "PermissionError")
        self.assertIsNone(details.get("backup_path"))  # IO_ERRORではバックアップを作成しない
        self.assertFalse(cm.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-08: CORRUPT時の原本保全 -> profiles.dat のハッシュ不変
    # ------------------------------------------------------------------
    def test_b01_08_corrupt_original_file_preserved(self):
        corrupt_bytes = b"CORRUPTED_HEADER_DATA_12345"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)
        original_hash = hashlib.sha256(corrupt_bytes).hexdigest()

        cm = ConfigManager()
        cm.load_profiles_with_status()

        self.assertTrue(os.path.exists(self.profiles_path))
        with open(self.profiles_path, "rb") as f:
            current_bytes = f.read()
        self.assertEqual(current_bytes, corrupt_bytes)
        self.assertEqual(hashlib.sha256(current_bytes).hexdigest(), original_hash)

    # ------------------------------------------------------------------
    # B01-09: CORRUPT時のコピー退避 -> 生バイト列の完全一致
    # ------------------------------------------------------------------
    def test_b01_09_corrupt_quarantine_raw_bytes_match(self):
        corrupt_bytes = b"BAD_PAYLOAD_FOR_QUARANTINE_TEST_9999"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        _, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        backup_path = details.get("backup_path")
        self.assertIsNotNone(backup_path)
        self.assertTrue(os.path.exists(backup_path))
        self.assertIn("profiles.dat.corrupt_", os.path.basename(backup_path))

        with open(backup_path, "rb") as bf:
            backup_bytes = bf.read()
        self.assertEqual(backup_bytes, corrupt_bytes)

    # ------------------------------------------------------------------
    # B01-10: DPAPI復号不能時のコピー退避 -> 元暗号化ファイルを保全
    # ------------------------------------------------------------------
    def test_b01_10_decrypt_error_quarantine_raw_bytes_match(self):
        cipher_bytes = b"MESA_DAT\x01REAL_HEADER_BUT_UNVERIFIABLE_DPAPI_BLOB"
        with open(self.profiles_path, "wb") as f:
            f.write(cipher_bytes)

        cm = ConfigManager()
        with patch("config_manager.dpapi_decrypt", side_effect=Exception("DPAPI Context Invalid")):
            _, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.DECRYPT_ERROR)
        backup_path = details.get("backup_path")
        self.assertIsNotNone(backup_path)
        self.assertTrue(os.path.exists(backup_path))
        self.assertIn("profiles.dat.unverifiable_", os.path.basename(backup_path))

        with open(backup_path, "rb") as bf:
            backup_bytes = bf.read()
        self.assertEqual(backup_bytes, cipher_bytes)

    # ------------------------------------------------------------------
    # B01-11: バックアップ作成失敗 -> 原本維持・通常保存禁止 (Fail-Closed)
    # ------------------------------------------------------------------
    def test_b01_11_backup_failure_still_fail_closed(self):
        corrupt_bytes = b"CANNOT_BACKUP_TEST"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        # 退避処理内で例外を発生させる
        with patch.object(cm, "_quarantine_profiles", return_value=None):
            _, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.CORRUPT)
        self.assertIsNone(details.get("backup_path"))
        # 原本は維持される
        self.assertTrue(os.path.exists(self.profiles_path))
        # 保存は拒絶される
        self.assertFalse(cm.is_profiles_save_permitted())
        with self.assertRaises(ProfilesCorruptionError):
            cm.save_profiles([{"name": "test"}])

    # ------------------------------------------------------------------
    # B01-12: 同一ファイル再読み込み -> 退避ファイルの無制限増殖防止
    # ------------------------------------------------------------------
    def test_b01_12_deduplication(self):
        corrupt_bytes = b"IDENTICAL_CORRUPT_BYTES_FOR_DEDUP"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        _, _, details1 = cm.load_profiles_with_status()
        backup_1 = details1.get("backup_path")
        self.assertIsNotNone(backup_1)

        # 複数回リロード
        _, _, details2 = cm.load_profiles_with_status()
        backup_2 = details2.get("backup_path")
        self.assertEqual(backup_1, backup_2)

        # ディレクトリ内の退避ファイル数を検証
        backups = [f for f in os.listdir(self.config_dir) if f.startswith("profiles.dat.corrupt_") and f.endswith(".bak")]
        self.assertEqual(len(backups), 1)

    # ------------------------------------------------------------------
    # B01-13: CORRUPT時の通常保存 -> 保存拒絶 (Fail-Closed)
    # ------------------------------------------------------------------
    def test_b01_13_corrupt_save_rejected(self):
        with open(self.profiles_path, "wb") as f:
            f.write(b"CORRUPT")

        cm = ConfigManager()
        cm.load_profiles_with_status()
        self.assertFalse(cm.is_profiles_save_permitted())

        with self.assertRaises(ProfilesCorruptionError):
            cm.save_profiles([{"id": "p1", "name": "Overwriting attempt", "environment": "TEST"}])

    # ------------------------------------------------------------------
    # B01-14: DPAPI復号不能時の通常保存 -> 保存拒絶 (Fail-Closed)
    # ------------------------------------------------------------------
    def test_b01_14_decrypt_error_save_rejected(self):
        with open(self.profiles_path, "wb") as f:
            f.write(b"MESA_DAT\x01SOME_CIPHER")

        cm = ConfigManager()
        with patch("config_manager.dpapi_decrypt", side_effect=Exception("Decryption error")):
            cm.load_profiles_with_status()

        self.assertFalse(cm.is_profiles_save_permitted())
        with self.assertRaises(ProfilesCorruptionError):
            cm.save_profiles([{"id": "p1", "name": "Overwriting attempt", "environment": "TEST"}])

    # ------------------------------------------------------------------
    # B01-15: IO_ERROR時の通常保存 -> 保存拒絶 (Fail-Closed)
    # ------------------------------------------------------------------
    def test_b01_15_io_error_save_rejected(self):
        with open(self.profiles_path, "wb") as f:
            f.write(b"MESA_DAT\x01SOME_CIPHER")

        cm = ConfigManager()
        with patch("builtins.open", side_effect=PermissionError("Locked")):
            cm.load_profiles_with_status()

        self.assertFalse(cm.is_profiles_save_permitted())
        with self.assertRaises(ProfilesCorruptionError):
            cm.save_profiles([{"id": "p1", "name": "Overwriting attempt", "environment": "TEST"}])

    # ------------------------------------------------------------------
    # B01-16: プロファイル画面起動時 -> デフォルト値による自動上書きなし
    # ------------------------------------------------------------------
    def test_b01_16_dialog_init_no_overwrite_on_abnormal(self):
        from profile_dialog_ctk import ProfileSettingsDialog

        corrupt_bytes = b"CORRUPTED_FOR_DIALOG_TEST"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.parent = None
        dialog.config_manager = cm

        with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg:
            mock_inst = MagicMock()
            mock_inst.result = "CANCEL"
            mock_prompt_dlg.return_value = mock_inst
            res = dialog._load_profiles_with_recovery()
            self.assertFalse(res)  # オープン中断
            mock_prompt_dlg.assert_called_once()
            self.assertEqual(mock_prompt_dlg.call_args[1].get("status"), "corrupt")

        # profiles.dat が上書きされていないこと
        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # B01-17: プロファイル追加・変更・削除 -> 異常状態では保存拒絶
    # ------------------------------------------------------------------
    def test_b01_17_dialog_commit_blocked_on_abnormal(self):
        from profile_dialog_ctk import ProfileSettingsDialog

        corrupt_bytes = b"CORRUPTED_FOR_COMMIT_TEST"
        with open(self.profiles_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        cm.load_profiles_with_status()

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.parent = None
        dialog.config_manager = cm
        dialog.profiles = [{"id": "p_new", "name": "New", "environment": "TEST"}]
        dialog.pending_delete_credentials = set()
        dialog.pending_api_keys = {}
        dialog._sync_form_into_current_profile = MagicMock()

        # _commit_storage 実行 -> Fail-Closed により例外送出
        with self.assertRaises(ProfilesCorruptionError):
            dialog._commit_storage()

        # profiles.dat は保護されている
        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # B01-18: APIキー資格情報 -> 異常時にも削除・変更されない
    # ------------------------------------------------------------------
    def test_b01_18_keyring_unmodified_on_abnormal(self):
        from profile_dialog_ctk import ProfileSettingsDialog

        with open(self.profiles_path, "wb") as f:
            f.write(b"MESA_DAT\x01UNVERIFIABLE_DATA")

        cm = ConfigManager()
        with patch("config_manager.dpapi_decrypt", side_effect=Exception("DPAPI Error")):
            cm.load_profiles_with_status()

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.parent = None
        dialog.config_manager = cm
        dialog.profiles = []
        dialog.pending_delete_credentials = {"existing_cred_1", "existing_cred_2"}
        dialog.pending_api_keys = {"new_cred": "secret_key"}
        dialog._sync_form_into_current_profile = MagicMock()

        with patch("profile_dialog_ctk.keyring.delete_password") as mock_del, \
             patch("profile_dialog_ctk.keyring.set_password") as mock_set:
            with self.assertRaises(ProfilesCorruptionError):
                dialog._commit_storage()

            # keyring 操作が一切行われていないこと
            mock_del.assert_not_called()
            mock_set.assert_not_called()

    # ------------------------------------------------------------------
    # B01-19: 正常時のプロファイル操作 -> 従来どおり保存可能
    # ------------------------------------------------------------------
    def test_b01_19_normal_profile_operations_permitted(self):
        cm = ConfigManager()
        test_profiles = [
            {
                "id": "p_valid_1",
                "name": "TEST",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "ref_valid_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "verified",
            }
        ]
        # 正常保存
        cm.save_profiles(test_profiles)
        self.assertEqual(cm.get_profiles_status(), ProfilesStatus.VALID)

        # 正常再読込
        reloaded, status, _ = cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.VALID)
        self.assertEqual(len(reloaded), 1)
        self.assertEqual(reloaded[0]["name"], "TEST")

        # 変更して再保存
        reloaded[0]["name"] = "TEST UPDATED"
        cm.save_profiles(reloaded)

        reloaded2 = cm.load_profiles()
        self.assertEqual(reloaded2[0]["name"], "TEST UPDATED")

    # ------------------------------------------------------------------
    # B01-20: 正常時のDPAPI暗号化・復号 -> 従来どおり動作
    # ------------------------------------------------------------------
    def test_b01_20_normal_dpapi_roundtrip(self):
        original_data = b"Hello, Windows DPAPI roundtrip security testing for MeSA!"
        cipher = dpapi_encrypt(original_data)
        self.assertNotEqual(cipher, original_data)

        decrypted = dpapi_decrypt(cipher)
        self.assertEqual(decrypted, original_data)

    # ------------------------------------------------------------------
    # B01-21: 未対応バージョン判定 -> UNSUPPORTED_VERSION (退避コピーなし)
    # ------------------------------------------------------------------
    def test_b01_21_unsupported_version_detected(self):
        v3_payload = b"MESA_DAT\x03SOME_FUTURE_VERSION_ENCRYPTED_DATA"
        with open(self.profiles_path, "wb") as f:
            f.write(v3_payload)

        cm = ConfigManager()
        data, status, details = cm.load_profiles_with_status()

        self.assertEqual(status, ProfilesStatus.UNSUPPORTED_VERSION)
        self.assertEqual(data, [])
        self.assertIn("未対応のプロファイル設定バージョン", details.get("error", ""))
        self.assertIn("https://mesa-jp.github.io/", details.get("error", ""))
        self.assertEqual(details.get("version"), 3)
        # 不要な退避コピーは作成しない（重複防止・原本保全）
        self.assertIsNone(details.get("backup_path"))
        self.assertFalse(cm.is_profiles_save_permitted())

    # ------------------------------------------------------------------
    # B01-22: 未対応バージョン時 -> DPAPI復号が呼び出されないこと
    # ------------------------------------------------------------------
    def test_b01_22_unsupported_version_no_dpapi_decrypt(self):
        v3_payload = b"MESA_DAT\x03FUTURE_DATA"
        with open(self.profiles_path, "wb") as f:
            f.write(v3_payload)

        cm = ConfigManager()
        with patch("config_manager.dpapi_decrypt") as mock_decrypt:
            cm.load_profiles_with_status()
            mock_decrypt.assert_not_called()

    # ------------------------------------------------------------------
    # B01-23: 未対応バージョン時 -> 原本のSHA-256が変わらないこと
    # ------------------------------------------------------------------
    def test_b01_23_unsupported_version_original_unmodified(self):
        v3_payload = b"MESA_DAT\x03ORIGINAL_FUTURE_PROFILES_BLOB"
        with open(self.profiles_path, "wb") as f:
            f.write(v3_payload)
        original_hash = hashlib.sha256(v3_payload).hexdigest()

        cm = ConfigManager()
        cm.load_profiles_with_status()

        with open(self.profiles_path, "rb") as f:
            current_bytes = f.read()
        self.assertEqual(hashlib.sha256(current_bytes).hexdigest(), original_hash)
        self.assertEqual(current_bytes, v3_payload)

    # ------------------------------------------------------------------
    # B01-24: 未対応バージョン時 -> 通常保存拒絶 (Fail-Closed)
    # ------------------------------------------------------------------
    def test_b01_24_unsupported_version_save_rejected(self):
        v3_payload = b"MESA_DAT\x03FUTURE_DATA"
        with open(self.profiles_path, "wb") as f:
            f.write(v3_payload)

        cm = ConfigManager()
        cm.load_profiles_with_status()
        self.assertFalse(cm.is_profiles_save_permitted())

        with self.assertRaises(ProfilesCorruptionError):
            cm.save_profiles([{"id": "p1", "name": "Overwriting attempt", "environment": "TEST"}])

    # ------------------------------------------------------------------
    # B01-25: 未対応バージョン時 -> ダイアログ通知がCORRUPTと区別されること
    # ------------------------------------------------------------------
    def test_b01_25_unsupported_version_dialog_notification(self):
        from profile_dialog_ctk import ProfileSettingsDialog

        v3_payload = b"MESA_DAT\x03FUTURE_DATA"
        with open(self.profiles_path, "wb") as f:
            f.write(v3_payload)

        cm = ConfigManager()
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.parent = None
        dialog.config_manager = cm

        with patch("profile_dialog_ctk.messagebox.showerror") as mock_err:
            res = dialog._load_profiles_with_recovery()
            self.assertFalse(res)  # オープン中断
            mock_err.assert_called_once()
            err_title = mock_err.call_args[0][0]
            err_body = mock_err.call_args[0][1]
            self.assertIn("未対応バージョン検知", err_title)
            self.assertIn("最新版のMeSA", err_body)
            self.assertIn("https://mesa-jp.github.io/", err_body)


if __name__ == "__main__":
    unittest.main()
