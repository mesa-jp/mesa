"""
MeSA Phase 3 - ISSUE-B01-R Automated Test Suite
プロファイル設定の明示的な再作成・復旧機能の検証 (B01R-01 〜 B01R-18)
"""

import os
import json
import time
import shutil
import hashlib
import tempfile
import unittest
from pathlib import Path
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
from profile_dialog_ctk import (
    ProfileSettingsDialog,
    ProfileRecoveryPromptDialog,
    ProfileRecreateConfirmDialog,
)


class TestProfilesRecreation(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_test_b01r_")
        self.app_dir = Path(self.test_dir) / "app_data"
        self.config_dir = self.app_dir / "config"
        self.records_dir = self.app_dir / "records"
        os.makedirs(self.config_dir, exist_ok=True)
        os.makedirs(self.records_dir, exist_ok=True)

        self.patcher_app_dir = patch("app_paths.get_app_data_root", return_value=self.app_dir)
        self.patcher_cfg_dir = patch("app_paths.get_config_dir", return_value=self.config_dir)
        self.patcher_rec_dir = patch("app_paths.get_records_dir", return_value=self.records_dir)
        self.patcher_profiles = patch("app_paths.get_profiles_path", return_value=self.config_dir / "profiles.dat")
        self.patcher_prompt = patch("app_paths.get_prompt_path", return_value=self.config_dir / "soap_instructions.txt")
        self.patcher_soap = patch("app_paths.get_soap_instructions_path", return_value=self.config_dir / "soap_instructions.txt")
        self.patcher_legacy_prompt = patch("app_paths.get_legacy_prompt_path", return_value=self.config_dir / "system_prompt.txt")
        self.patcher_dict = patch("app_paths.get_dict_path", return_value=self.config_dir / "medical_dictionary.json")
        self.patcher_settings = patch("app_paths.get_app_settings_path", return_value=self.config_dir / "app_settings.json")

        self.patcher_app_dir.start()
        self.patcher_cfg_dir.start()
        self.patcher_rec_dir.start()
        self.patcher_profiles.start()
        self.patcher_prompt.start()
        self.patcher_soap.start()
        self.patcher_legacy_prompt.start()
        self.patcher_dict.start()
        self.patcher_settings.start()

        self.cm = ConfigManager()
        self.profiles_path = self.cm.profiles_path

    def tearDown(self):
        self.patcher_settings.stop()
        self.patcher_dict.stop()
        self.patcher_legacy_prompt.stop()
        self.patcher_soap.stop()
        self.patcher_prompt.stop()
        self.patcher_profiles.stop()
        self.patcher_rec_dir.stop()
        self.patcher_cfg_dir.stop()
        self.patcher_app_dir.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _write_corrupt_profiles(self, content=b"CORRUPTED_PROFILES_TEST_DATA_MESA"):
        with open(self.profiles_path, "wb") as f:
            f.write(content)
        return content

    def test_b01r_01_corrupt_shows_recreate_dialog(self):
        """1. CORRUPT検知時、復旧案内ダイアログ（ProfileRecoveryPromptDialog）が表示されること"""
        self._write_corrupt_profiles()
        _, status, _ = self.cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.CORRUPT)

        with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg:
            mock_prompt_instance = MagicMock()
            mock_prompt_instance.result = "CANCEL"
            mock_prompt_dlg.return_value = mock_prompt_instance

            dialog = MagicMock()
            dialog.config_manager = self.cm
            dialog.parent = None
            dialog.profiles = []

            result = ProfileSettingsDialog._load_profiles_with_recovery(dialog)

            self.assertFalse(result)
            mock_prompt_dlg.assert_called_once()
            _, kwargs = mock_prompt_dlg.call_args
            self.assertEqual(kwargs.get("status"), "corrupt")

    def test_b01r_02_quarantine_failure_aborts_recreation(self):
        """2. 退避コピー作成に失敗した場合、新規作成処理が安全に中断し元ファイルが維持されること"""
        orig_bytes = self._write_corrupt_profiles()
        _, _, details = self.cm.load_profiles_with_status()
        backup_path = details.get("backup_path")
        if backup_path and os.path.exists(backup_path):
            os.remove(backup_path)
        self.cm._profiles_details["backup_path"] = None

        # 退避ファイル作成を失敗させるモック
        with patch.object(self.cm, "_quarantine_profiles", return_value=None):
            with self.assertRaises(ProfileSecurityError) as ctx:
                self.cm.recreate_profiles_with_verified_backup()
            self.assertIn("退避コピーの作成に失敗", str(ctx.exception))

        # 元ファイルが一切変更されていないことを確認
        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), orig_bytes)

    def test_b01r_03_quarantine_verification_hash_mismatch(self):
        """3. 退避ファイルのハッシュ不一致時に新規作成が拒絶され、元ファイルが維持されること"""
        orig_bytes = self._write_corrupt_profiles()
        _, _, details = self.cm.load_profiles_with_status()
        backup_path = details.get("backup_path")
        self.assertTrue(os.path.exists(backup_path))

        # 退避ファイルを改ざん（ハッシュ不一致を誘発）
        with open(backup_path, "wb") as bf:
            bf.write(b"TAMPERED_BACKUP_CONTENT")

        with self.assertRaises(ProfileSecurityError) as ctx:
            self.cm.recreate_profiles_with_verified_backup()
        self.assertTrue(
            any(w in str(ctx.exception) for w in ["ハッシュが一致しません", "サイズが一致しません"]),
            f"Unexpected error: {ctx.exception}",
        )

        # 元ファイルが不変であること
        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), orig_bytes)

    def test_b01r_04_decrypt_error_shows_environment_warning(self):
        """4. DECRYPT_ERROR検知時、環境不一致に関する強い警告ダイアログが表示されること"""
        # 有効ヘッダ＋復号不能データ
        with open(self.profiles_path, "wb") as f:
            f.write(DPAPI_HEADER + b"INVALID_ENCRYPTED_BLOB_FOR_DPAPI")

        with patch("config_manager.dpapi_decrypt", side_effect=Exception("CryptUnprotectData failed: Access denied")):
            _, status, _ = self.cm.load_profiles_with_status()
            self.assertEqual(status, ProfilesStatus.DECRYPT_ERROR)

            with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg:
                mock_prompt_instance = MagicMock()
                mock_prompt_instance.result = "CANCEL"
                mock_prompt_dlg.return_value = mock_prompt_instance

                dialog = MagicMock()
                dialog.config_manager = self.cm
                dialog.parent = None
                dialog.profiles = []

                result = ProfileSettingsDialog._load_profiles_with_recovery(dialog)

                self.assertFalse(result)
                mock_prompt_dlg.assert_called_once()
                _, kwargs = mock_prompt_dlg.call_args
                self.assertEqual(kwargs.get("status"), "decrypt_error")

    def test_b01r_05_decrypt_error_cancel_keeps_original(self):
        """5. DECRYPT_ERROR時に操作をキャンセルした場合、元ファイルが1バイトも変更されないこと"""
        orig_data = DPAPI_HEADER + b"CIPHERTEXT_DECRYPT_FAIL_CASE"
        with open(self.profiles_path, "wb") as f:
            f.write(orig_data)

        with patch("config_manager.dpapi_decrypt", side_effect=Exception("DPAPI error")):
            self.cm.load_profiles_with_status()

            with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg:
                mock_inst = MagicMock()
                mock_inst.result = "CANCEL"
                mock_prompt_dlg.return_value = mock_inst

                dialog = MagicMock()
                dialog.config_manager = self.cm
                dialog.parent = None
                dialog.profiles = []

                res = ProfileSettingsDialog._load_profiles_with_recovery(dialog)
                self.assertFalse(res)

        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), orig_data)

    def test_b01r_06_io_error_prohibits_recreation(self):
        """6. IO_ERROR検知時は新規作成が禁止され、専用メソッド呼び出しも拒絶されること"""
        self.cm._profiles_status = ProfilesStatus.IO_ERROR

        with self.assertRaises(ProfileSecurityError) as ctx:
            self.cm.recreate_profiles_with_verified_backup()
        self.assertIn("安全保護規則により新規作成は禁止されています", str(ctx.exception))

        # ダイアログ側でも新規作成ダイアログは起動せずエラー表示となること
        with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg, \
             patch("profile_dialog_ctk.messagebox.showerror") as mock_err:
            dialog = MagicMock()
            dialog.config_manager = self.cm
            dialog.parent = None
            dialog.profiles = []

            with patch.object(self.cm, "load_profiles_with_status", return_value=([], "io_error", {"error": "OS I/O error"})):
                res = ProfileSettingsDialog._load_profiles_with_recovery(dialog)

            self.assertFalse(res)
            mock_prompt_dlg.assert_not_called()
            mock_err.assert_called_once()
            self.assertIn("ファイルアクセスエラー", mock_err.call_args[0][0])

    def test_b01r_07_unsupported_version_prohibits_recreation(self):
        """7. UNSUPPORTED_VERSION検知時は新規作成が禁止され、旧版による上書きが完全に遮断されること"""
        # バージョン2（未対応）
        with open(self.profiles_path, "wb") as f:
            f.write(b"MESA_DAT\x02" + b"FUTURE_VERSION_PAYLOAD")

        data, status, _ = self.cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.UNSUPPORTED_VERSION)

        with self.assertRaises(ProfileSecurityError) as ctx:
            self.cm.recreate_profiles_with_verified_backup()
        self.assertIn("安全保護規則により新規作成は禁止されています", str(ctx.exception))

        with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt_dlg, \
             patch("profile_dialog_ctk.messagebox.showerror") as mock_err:
            dialog = MagicMock()
            dialog.config_manager = self.cm
            dialog.parent = None
            dialog.profiles = []

            res = ProfileSettingsDialog._load_profiles_with_recovery(dialog)

            self.assertFalse(res)
            mock_prompt_dlg.assert_not_called()
            mock_err.assert_called_once()
            self.assertIn("未対応バージョン検知", mock_err.call_args[0][0])

    def test_b01r_08_final_confirm_cancel_keeps_original(self):
        """8. 最終確認ダイアログでキャンセルした場合、新規作成は実行されず元ファイルが維持されること"""
        orig_bytes = self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        with patch("profile_dialog_ctk.ProfileRecoveryPromptDialog") as mock_prompt, \
             patch("profile_dialog_ctk.ProfileRecreateConfirmDialog") as mock_confirm:
            inst_prompt = MagicMock()
            inst_prompt.result = "RECREATE"
            mock_prompt.return_value = inst_prompt

            inst_confirm = MagicMock()
            inst_confirm.result = "CANCEL"
            mock_confirm.return_value = inst_confirm

            dialog = MagicMock()
            dialog.config_manager = self.cm
            dialog.parent = None
            dialog.profiles = []

            res = ProfileSettingsDialog._load_profiles_with_recovery(dialog)
            self.assertFalse(res)

        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), orig_bytes)

    def test_b01r_09_recreation_creates_valid_dpapi_profiles(self):
        """9. 全承認後、新規 profiles.dat が DPAPI暗号化 + MESA_DAT\\x01 ヘッダで正しく生成されること"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        new_profiles, backup_path = self.cm.recreate_profiles_with_verified_backup()
        self.assertEqual(len(new_profiles), 2)

        # ファイル形式検査
        with open(self.profiles_path, "rb") as f:
            raw = f.read()

        self.assertTrue(raw.startswith(b"MESA_DAT\x01"))
        ciphertext = raw[9:]
        decrypted = dpapi_decrypt(ciphertext)
        loaded = json.loads(decrypted.decode("utf-8"))
        self.assertEqual(len(loaded), 2)
        self.assertEqual(loaded[0]["environment"], "TEST")
        self.assertEqual(loaded[1]["environment"], "PRODUCTION")

    def test_b01r_10_recreation_preserves_backup_file(self):
        """10. 新規作成完了後も、原本の破損データを持つ .bak ファイルがディスク上に確実に残存すること"""
        corrupt_bytes = self._write_corrupt_profiles(b"MESA_ORIGINAL_CORRUPT_BYTES_PERSISTENCE")
        self.cm.load_profiles_with_status()

        _, backup_path = self.cm.recreate_profiles_with_verified_backup()

        self.assertTrue(os.path.exists(backup_path))
        with open(backup_path, "rb") as bf:
            self.assertEqual(bf.read(), corrupt_bytes)

    def test_b01r_11_recreation_readback_verification(self):
        """11. 再作成完了直後の load_profiles_with_status が VALID ('ok') を返し通常保存可能になること"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        self.cm.recreate_profiles_with_verified_backup()

        data, status, details = self.cm.load_profiles_with_status()
        self.assertEqual(status, ProfilesStatus.VALID)
        self.assertTrue(self.cm.is_profiles_save_permitted())
        self.assertEqual(len(data), 2)

    def test_b01r_12_recreation_atomic_write_failure_preserves_both(self):
        """12. 新規作成のアトミック置換処理中にエラーが発生した場合、元ファイルと退避ファイルが両方保全されること"""
        orig_bytes = self._write_corrupt_profiles(b"ORIGINAL_BYTES_FAIL_SAFE_TEST")
        _, _, details = self.cm.load_profiles_with_status()
        backup_path = details.get("backup_path")

        with patch("config_manager.atomic_write_bytes", side_effect=OSError("Simulated disk error")):
            with self.assertRaises(ProfileSecurityError) as ctx:
                self.cm.recreate_profiles_with_verified_backup()
            self.assertIn("アトミック書き込みに失敗", str(ctx.exception))

        # 元ファイルおよび退避ファイルが保全されていること
        with open(self.profiles_path, "rb") as f:
            self.assertEqual(f.read(), orig_bytes)
        with open(backup_path, "rb") as bf:
            self.assertEqual(bf.read(), orig_bytes)

    def test_b01r_13_new_profiles_both_inactive(self):
        """13. 新規作成されたプロファイルが TEST/PRODUCTION ともに is_active == False で自動選択されないこと"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        new_profiles, _ = self.cm.recreate_profiles_with_verified_backup()

        for p in new_profiles:
            self.assertFalse(p.get("is_active"), f"Profile {p.get('name')} must not be active")
        self.assertEqual(new_profiles[0]["environment"], "TEST")
        self.assertEqual(new_profiles[1]["environment"], "PRODUCTION")

    def test_b01r_14_recording_and_sending_blocked_until_activated(self):
        """14. 新規作成直後（両方非アクティブ）は current_env='UNCONFIGURED' で録音・AI送信が拒絶されること"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()
        self.cm.recreate_profiles_with_verified_backup()

        from main import MeSAPrototypeApp

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.config_manager = self.cm
        app.update_header()

        # 1. ヘッダ状態
        self.assertEqual(app.current_env, "UNCONFIGURED")
        self.assertIsNone(app.get_active_profile())

        # 2. 録音可否チェック
        is_ready, err_title, err_msg, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertEqual(err_title, "録音開始エラー (接続環境未設定)")

        # 3. 送信可否チェック
        dummy_wav = os.path.join(self.records_dir, "test_audio.wav")
        with open(dummy_wav, "wb") as wf:
            wf.write(b"RIFFdummyWAVEfmt ")

        with patch("main.ctk_messagebox.show_error") as mock_err:
            app._start_transmission_thread(target_path=dummy_wav, send_mode="normal", is_external=False)
            mock_err.assert_called_once()
            self.assertIn("接続先エラー", mock_err.call_args[0][0])
            self.assertIn("アクティブな接続プロファイルが設定されていません", mock_err.call_args[0][1])

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_b01r_15_keyring_api_keys_not_deleted(self):
        """15. 再作成処理および通常保存において、既存のWindows資格情報マネージャー（keyring）APIキーが削除されないこと"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        with patch("keyring.delete_password") as mock_delete:
            new_profs, _ = self.cm.recreate_profiles_with_verified_backup()
            mock_delete.assert_not_called()

            # 設定画面経由のコミットでも削除キューが空なら keyring.delete_password は呼ばれない
            dialog = MagicMock()
            dialog.config_manager = self.cm
            dialog.profiles = new_profs
            dialog.pending_delete_credentials = set()
            dialog.pending_api_keys = {}
            dialog.on_profile_activated = None

            ProfileSettingsDialog._commit_storage(dialog)
            mock_delete.assert_not_called()

    def test_b01r_16_adc_and_hmac_untouched(self):
        """16. 再作成処理において、Google ADCおよびHMACキー保管庫が一切変更・再生成されないこと"""
        self._write_corrupt_profiles()
        self.cm.load_profiles_with_status()

        with patch("key_vault_manager.KeyringVaultManager.create_new_vault_keys") as mock_hmac_gen, \
             patch("key_vault_manager.KeyringVaultManager.set_feature_upgrade_confirmed") as mock_upgrade:

            self.cm.recreate_profiles_with_verified_backup()

            mock_hmac_gen.assert_not_called()
            mock_upgrade.assert_not_called()

    def test_b01r_17_valid_profiles_unaffected(self):
        """17. 正常な profiles.dat に対する再作成呼び出しは拒絶されること (ProfileSecurityError)"""
        # 正常プロファイルを作成
        valid_profiles = [
            {
                "id": "p1",
                "name": "TEST",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_1",
                "project_id": "",
                "is_active": True,
                "api_verification_status": "unverified",
            }
        ]
        self.cm.save_profiles(valid_profiles)
        self.assertEqual(self.cm.get_profiles_status(), ProfilesStatus.VALID)

        with self.assertRaises(ProfileSecurityError) as ctx:
            self.cm.recreate_profiles_with_verified_backup()
        self.assertIn("プロファイル設定ファイルは異常状態ではないため", str(ctx.exception))

    def test_b01r_18_regression_first_launch_unaffected(self):
        """18. 初回起動時の未作成状態 (NOT_FOUND) ではTEST/PROD双方が非アクティブで作成されること"""
        if os.path.exists(self.profiles_path):
            os.remove(self.profiles_path)

        data = self.cm.load_profiles()
        self.assertEqual(len(data), 2)
        # 初回起動のデフォルトではTEST・PRODともに非アクティブ
        self.assertFalse(data[0]["is_active"])
        self.assertFalse(data[1]["is_active"])
        self.assertEqual(data[0]["environment"], "TEST")
        self.assertEqual(data[1]["environment"], "PRODUCTION")


if __name__ == "__main__":
    unittest.main()
