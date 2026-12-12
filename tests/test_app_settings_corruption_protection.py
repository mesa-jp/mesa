"""
MeSA Phase 3 - ISSUE-A02 Automated Test Suite
app_settings.json 破損検出・コピー退避・Fail-Closed検証 (A02-01 〜 A02-18)
"""

import os
import json
import time
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from config_manager import (
    ConfigManager,
    AppSettingsStatus,
    AppSettingsCorruptionError,
)
from key_vault_manager import (
    KeyringVaultManager,
    DetectionDecision,
)


class TestAppSettingsCorruptionProtection(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_test_a02_")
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

        self.settings_path = os.path.join(self.config_dir, "app_settings.json")

    def tearDown(self):
        patch.stopall()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # A02-01: ファイル非存在 (NOT_FOUND) -> 初回起動
    # ------------------------------------------------------------------
    def test_a02_01_not_found(self):
        if os.path.exists(self.settings_path):
            os.remove(self.settings_path)

        cm = ConfigManager()
        data, status, details = cm.load_app_settings_with_status()

        self.assertEqual(status, AppSettingsStatus.NOT_FOUND)
        self.assertEqual(details, {})
        self.assertIsInstance(data, dict)
        self.assertIn("input_device", data)
        self.assertIn("include_consultation_time", data)
        self.assertTrue(cm.is_app_settings_save_permitted())

        # 保存実行 -> 成功し VALID へ遷移
        save_data = {"input_device": "Mic_A", "include_consultation_time": True}
        cm.save_app_settings(save_data)

        self.assertTrue(os.path.exists(self.settings_path))
        self.assertEqual(cm.get_app_settings_status(), AppSettingsStatus.VALID)

        # 再読み込みで正常取得
        loaded, st, _ = cm.load_app_settings_with_status()
        self.assertEqual(st, AppSettingsStatus.LEGACY_VALID)  # security キーなし
        self.assertEqual(loaded.get("input_device"), "Mic_A")

    # ------------------------------------------------------------------
    # A02-02: 正常な現行設定 (VALID)
    # ------------------------------------------------------------------
    def test_a02_02_valid(self):
        valid_data = {
            "input_device": "Default_Mic",
            "input_hostapi": 1,
            "test_history": ["entry1"],
            "include_consultation_time": True,
            "security": {
                "hmac_vault_initialized": True,
                "vault_initialized_at": "2026-01-01T00:00:00Z",
            },
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(valid_data, f)

        cm = ConfigManager()
        data, status, details = cm.load_app_settings_with_status()

        self.assertEqual(status, AppSettingsStatus.VALID)
        self.assertEqual(details, {})
        self.assertEqual(data["input_device"], "Default_Mic")
        self.assertTrue(cm.is_app_settings_save_permitted())

        # 通常保存可能
        data["input_device"] = "Updated_Mic"
        cm.save_app_settings(data)
        self.assertEqual(cm.get_app_settings_status(), AppSettingsStatus.VALID)

    # ------------------------------------------------------------------
    # A02-03: 正常な旧形式設定 (LEGACY_VALID: securityキーなし)
    # ------------------------------------------------------------------
    def test_a02_03_legacy_valid(self):
        legacy_data = {
            "input_device": "Old_Mic",
            "input_hostapi": 0,
            "test_history": [],
            "include_consultation_time": False,
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(legacy_data, f)

        cm = ConfigManager()
        data, status, details = cm.load_app_settings_with_status()

        self.assertEqual(status, AppSettingsStatus.LEGACY_VALID)
        self.assertEqual(details, {})
        self.assertEqual(data["input_device"], "Old_Mic")
        self.assertTrue(cm.is_app_settings_save_permitted())

        # 保存実行可能
        cm.save_app_settings(data)
        self.assertEqual(cm.get_app_settings_status(), AppSettingsStatus.VALID)

    # ------------------------------------------------------------------
    # A02-04: JSON構文破損 (CORRUPT) -> コピー退避・元ファイル維持・Fail-Closed
    # ------------------------------------------------------------------
    def test_a02_04_json_syntax_corrupt(self):
        corrupt_bytes = b'{"input_device": "Mic", "security": {broken_json...'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        data, status, details = cm.load_app_settings_with_status()

        self.assertEqual(status, AppSettingsStatus.CORRUPT)
        self.assertIn("error", details)
        backup_path = details.get("backup_path")
        self.assertIsNotNone(backup_path)
        self.assertTrue(os.path.exists(backup_path))

        # 退避ファイル内容が生バイトと完全一致することを確認
        with open(backup_path, "rb") as bf:
            self.assertEqual(bf.read(), corrupt_bytes)

        # 元ファイルが維持されていること（削除・リネームされていない）
        self.assertTrue(os.path.exists(self.settings_path))
        with open(self.settings_path, "rb") as orig_f:
            self.assertEqual(orig_f.read(), corrupt_bytes)

        # 保存拒絶 (Fail-Closed)
        self.assertFalse(cm.is_app_settings_save_permitted())
        with self.assertRaises(AppSettingsCorruptionError):
            cm.save_app_settings({"input_device": "Malicious_Overwrite"})

        # 上書きされていないことを再確認
        with open(self.settings_path, "rb") as orig_f:
            self.assertEqual(orig_f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-05: ルートJSONが辞書でない (配列・文字列等) (CORRUPT)
    # ------------------------------------------------------------------
    def test_a02_05_root_not_dict(self):
        corrupt_cases = [b"[1, 2, 3]", b'"string_only"', b'12345']
        for raw in corrupt_cases:
            with open(self.settings_path, "wb") as f:
                f.write(raw)

            cm = ConfigManager()
            data, status, details = cm.load_app_settings_with_status()

            self.assertEqual(status, AppSettingsStatus.CORRUPT)
            self.assertFalse(cm.is_app_settings_save_permitted())
            with self.assertRaises(AppSettingsCorruptionError):
                cm.save_app_settings({"input_device": "New"})
            with open(self.settings_path, "rb") as f:
                self.assertEqual(f.read(), raw)

    # ------------------------------------------------------------------
    # A02-06: security ブロック破損 (非辞書 / 非真偽値) (CORRUPT)
    # ------------------------------------------------------------------
    def test_a02_06_security_block_corrupt(self):
        cases = [
            json.dumps({"security": "invalid_string"}).encode("utf-8"),
            json.dumps({"security": ["invalid", "list"]}).encode("utf-8"),
            json.dumps({"security": {"hmac_vault_initialized": "yes"}}).encode("utf-8"),
            json.dumps({"security": {"hmac_vault_initialized": 1}}).encode("utf-8"),
            json.dumps({"security": {"hmac_vault_initialized": None}}).encode("utf-8"),
        ]
        for raw in cases:
            with open(self.settings_path, "wb") as f:
                f.write(raw)

            cm = ConfigManager()
            data, status, details = cm.load_app_settings_with_status()

            self.assertEqual(status, AppSettingsStatus.CORRUPT)
            self.assertFalse(cm.is_app_settings_save_permitted())
            with self.assertRaises(AppSettingsCorruptionError):
                cm.save_app_settings({"test": 1})
            with open(self.settings_path, "rb") as f:
                self.assertEqual(f.read(), raw)

    # ------------------------------------------------------------------
    # A02-07: 多重起動時の退避ファイル増殖抑止 (同一ハッシュ照合)
    # ------------------------------------------------------------------
    def test_a02_07_quarantine_duplicate_prevention_same_hash(self):
        corrupt_bytes = b'{"corrupted": true, broken'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        # 1回目の読み込み
        cm1 = ConfigManager()
        _, status1, details1 = cm1.load_app_settings_with_status()
        backup1 = details1.get("backup_path")
        self.assertIsNotNone(backup1)

        # 2回目・3回目の読み込み (同一内容)
        cm2 = ConfigManager()
        _, status2, details2 = cm2.load_app_settings_with_status()
        backup2 = details2.get("backup_path")

        cm3 = ConfigManager()
        _, status3, details3 = cm3.load_app_settings_with_status()
        backup3 = details3.get("backup_path")

        # 同一パスが再利用され、ファイル数が増殖していないこと
        self.assertEqual(backup1, backup2)
        self.assertEqual(backup1, backup3)

        bak_files = [f for f in os.listdir(self.config_dir) if f.startswith("app_settings.json.corrupt_") and f.endswith(".bak")]
        self.assertEqual(len(bak_files), 1)

    # ------------------------------------------------------------------
    # A02-08: 異なる破損内容では新規退避ファイルが生成されること
    # ------------------------------------------------------------------
    def test_a02_08_quarantine_new_backup_on_different_content(self):
        corrupt_bytes_1 = b'{"corrupted": 1, broken'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes_1)

        cm1 = ConfigManager()
        _, _, details1 = cm1.load_app_settings_with_status()
        backup1 = details1.get("backup_path")

        time.sleep(1.1)  # タイムスタンプ差異確保

        corrupt_bytes_2 = b'{"corrupted": 2, different_broken'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes_2)

        cm2 = ConfigManager()
        _, _, details2 = cm2.load_app_settings_with_status()
        backup2 = details2.get("backup_path")

        self.assertNotEqual(backup1, backup2)
        bak_files = [f for f in os.listdir(self.config_dir) if f.startswith("app_settings.json.corrupt_") and f.endswith(".bak")]
        self.assertEqual(len(bak_files), 2)

    # ------------------------------------------------------------------
    # A02-09: save_mic_settings 経由の Fail-Closed
    # ------------------------------------------------------------------
    def test_a02_09_save_mic_settings_fail_closed(self):
        corrupt_bytes = b'{"mic": "broken...'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        with self.assertRaises(AppSettingsCorruptionError):
            cm.save_mic_settings("NewMic", 1, [])

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-10: clean_audio_retention_days_from_file 経由の Fail-Closed
    # ------------------------------------------------------------------
    def test_a02_10_clean_audio_retention_days_fail_closed(self):
        corrupt_bytes = b'{"audio_retention_days": 30, invalid_syntax'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        res = cm.clean_audio_retention_days_from_file()
        self.assertFalse(res)

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-11: key_vault_manager.set_feature_upgrade_confirmed の Fail-Closed
    # ------------------------------------------------------------------
    def test_a02_11_key_vault_manager_upgrade_confirmed_fail_closed(self):
        corrupt_bytes = b'{"security": {"broken": true...'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        kv = KeyringVaultManager()
        with self.assertRaises(AppSettingsCorruptionError):
            kv.set_feature_upgrade_confirmed(self.config_dir)

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-12: key_vault_manager.evaluate_initial_setup_state での判定不能判定
    # ------------------------------------------------------------------
    def test_a02_12_key_vault_manager_evaluate_state_indeterminate(self):
        kv = KeyringVaultManager()

        # 構文破損
        with open(self.settings_path, "wb") as f:
            f.write(b'{broken json')
        dec = kv.evaluate_initial_setup_state(self.config_dir, self.records_dir, keys_exist=False)
        self.assertEqual(dec, DetectionDecision.INDETERMINATE_INIT_STATE)

        # 非辞書
        with open(self.settings_path, "wb") as f:
            f.write(b'[1, 2, 3]')
        dec = kv.evaluate_initial_setup_state(self.config_dir, self.records_dir, keys_exist=False)
        self.assertEqual(dec, DetectionDecision.INDETERMINATE_INIT_STATE)

        # security ブロック破損 (非真偽値)
        with open(self.settings_path, "wb") as f:
            f.write(json.dumps({"security": {"hmac_vault_initialized": "yes"}}).encode("utf-8"))
        dec = kv.evaluate_initial_setup_state(self.config_dir, self.records_dir, keys_exist=False)
        self.assertEqual(dec, DetectionDecision.INDETERMINATE_INIT_STATE)

        # 絶対に INITIAL_CLEAN_SETUP にならないこと
        self.assertNotEqual(dec, DetectionDecision.INITIAL_CLEAN_SETUP)

    # ------------------------------------------------------------------
    # A02-13: IO_ERROR 分類 (PermissionError, OSError)
    # ------------------------------------------------------------------
    def test_a02_13_io_error_handling(self):
        with open(self.settings_path, "wb") as f:
            f.write(b'{"valid": true}')

        cm = ConfigManager()
        with patch("builtins.open", side_effect=PermissionError("Access denied")):
            data, status, details = cm.load_app_settings_with_status()

            self.assertEqual(status, AppSettingsStatus.IO_ERROR)
            self.assertEqual(details.get("type"), "PermissionError")
            self.assertIsNone(details.get("backup_path"))
            self.assertFalse(cm.is_app_settings_save_permitted())

            with self.assertRaises(AppSettingsCorruptionError):
                cm.save_app_settings({"test": 1})

        # .bak ファイルが作成されていないこと (I/Oエラーは一時的障害のため退避しない)
        bak_files = [f for f in os.listdir(self.config_dir) if f.startswith("app_settings.json.corrupt_")]
        self.assertEqual(len(bak_files), 0)

    # ------------------------------------------------------------------
    # A02-14: コピー退避失敗時でも Fail-Closed を維持すること
    # ------------------------------------------------------------------
    def test_a02_14_quarantine_failure_resilience(self):
        corrupt_bytes = b'{"corrupted": true'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        with patch.object(cm, "_quarantine_corrupt_app_settings", return_value=None):
            data, status, details = cm.load_app_settings_with_status()

            self.assertEqual(status, AppSettingsStatus.CORRUPT)
            self.assertIsNone(details.get("backup_path"))
            self.assertFalse(cm.is_app_settings_save_permitted())

            with self.assertRaises(AppSettingsCorruptionError):
                cm.save_app_settings({"test": 1})

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-15: mic_dialog_ctk のクラッシュ防止と保存エラー通知
    # ------------------------------------------------------------------
    def test_a02_15_mic_dialog_resilience(self):
        corrupt_bytes = b'{"corrupted": true'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        from mic_dialog_ctk import MicrophoneSettingsDialog

        dialog_mock = MagicMock(spec=MicrophoneSettingsDialog)
        dialog_mock.config_manager = cm
        dialog_mock.logger = MagicMock()
        dialog_mock.test_history = [{"name": "dev", "hostapi": "1", "status": "verified"}]
        dialog_mock.saved_mic = "New_Mic"
        dialog_mock.saved_api = 1
        dialog_mock.on_settings_changed = None

        # 1. cleanup_stale_test_history
        valid_dev_item = [{"name": "dev", "hostapi": "1", "status": "verified"}]
        with patch("mic_dialog_ctk.filter_test_history_against_devices", return_value=(valid_dev_item, True)):
            changed = MicrophoneSettingsDialog.cleanup_stale_test_history(dialog_mock, {("dev", "1")})
            self.assertTrue(changed)
            # クラッシュせず warning が記録されること
            dialog_mock.logger.warning.assert_called()

        # 2. _record_test_result
        dialog_mock.device_items = []
        dialog_mock.combo_mic = MagicMock()
        dialog_mock.combo_mic_var = MagicMock()
        dialog_mock._apply_menu_item_colors = MagicMock()
        dialog_mock._update_mic_status_label = MagicMock()
        dialog_mock._is_active_mic = MagicMock(return_value=False)
        MicrophoneSettingsDialog._record_test_result(dialog_mock, "TestMic", 1, "verified", "")
        dialog_mock.logger.warning.assert_called()

        # 3. _save_mic_settings_to_storage (messagebox 表示と False 返却)
        with patch("tkinter.messagebox.showerror") as mock_box:
            res = MicrophoneSettingsDialog._save_mic_settings_to_storage(dialog_mock)
            self.assertFalse(res)
            mock_box.assert_called_once()

        # 原本ファイルが保持されていること
        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-16: prompt_dialog_ctk の破損時 Fail-Closed とエラー通知
    # ------------------------------------------------------------------
    def test_a02_16_prompt_dialog_resilience(self):
        corrupt_bytes = b'{"corrupted": true'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        from prompt_dialog_ctk import PromptSettingsDialog

        dialog_mock = MagicMock(spec=PromptSettingsDialog)
        dialog_mock.config_manager = cm
        dialog_mock.logger = MagicMock()
        dialog_mock.text_instructions = MagicMock()
        dialog_mock.text_instructions.get.return_value = "SOAP instruction text"
        dialog_mock.var_include_time = MagicMock()
        dialog_mock.var_include_time.get.return_value = True
        dialog_mock.on_settings_saved = None

        with patch("tkinter.messagebox.showerror") as mock_box:
            res = PromptSettingsDialog._commit_settings_to_storage(dialog_mock)
            self.assertFalse(res)
            mock_box.assert_called_once()

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-17: Google AI Studio APIキー・Vertex AI ADC の完全独立性
    # ------------------------------------------------------------------
    def test_a02_17_ai_credentials_independence(self):
        corrupt_bytes = b'{"corrupted": "critical_settings_corrupt"}'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()

        # プロファイル (APIキー・ADC設定) の保存と読み込み
        profiles = [
            {
                "id": "p_test",
                "name": "TEST Profile",
                "environment": "TEST",
                "provider": "google_ai_studio",
                "model": "gemini-3.5-flash-lite",
                "region": "",
                "auth_type": "api_key",
                "credential_ref": "cred_studio_key_123",
                "project_id": "",
                "is_active": True,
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
                "project_id": "mesa-clinic-prod",
                "is_active": False,
            },
        ]

        # app_settings.json が破損していてもプロファイル保存・読込は安全に行える
        cm.save_profiles(profiles)
        loaded_profiles = cm.load_profiles()

        self.assertEqual(len(loaded_profiles), 2)
        self.assertEqual(loaded_profiles[0]["credential_ref"], "cred_studio_key_123")
        self.assertEqual(loaded_profiles[1]["project_id"], "mesa-clinic-prod")

        # app_settings.json は破損のまま保護されていること
        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)

    # ------------------------------------------------------------------
    # A02-18: コピー退避の fsync およびサイズ検証
    # ------------------------------------------------------------------
    def test_a02_18_backup_fsync_and_size_verification(self):
        corrupt_bytes = b'{"corrupted_data": "sample"}'
        cm = ConfigManager()

        with patch("os.fsync") as mock_fsync:
            backup_path = cm._quarantine_corrupt_app_settings(corrupt_bytes)
            self.assertIsNotNone(backup_path)
            self.assertTrue(os.path.exists(backup_path))
            mock_fsync.assert_called()
            self.assertEqual(os.path.getsize(backup_path), len(corrupt_bytes))

    # ------------------------------------------------------------------
    # ISSUE-A02: 連続読み込みにおける状態フラグ残留防止とクリーンアップ検証
    # ------------------------------------------------------------------
    def test_a02_19_sequential_load_with_key_then_without_key(self):
        """テストA: 旧キー有り → 旧キー無しの連続読み込みでフラグが残留せず不要な保存が発生しないこと"""
        data_with_key = {
            "input_device": "Mic1",
            "audio_retention_days": 14,
            "security": {"hmac_vault_initialized": True}
        }
        data_without_key = {
            "input_device": "Mic2",
            "security": {"hmac_vault_initialized": True}
        }

        cm = ConfigManager()

        # 1回目: audio_retention_days あり
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_with_key, f)
        d1, s1, det1 = cm.load_app_settings_with_status()
        self.assertTrue(det1.get("has_audio_retention_days", False))
        self.assertNotIn("audio_retention_days", d1)

        # 2回目: audio_retention_days なし
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_without_key, f)
        d2, s2, det2 = cm.load_app_settings_with_status()
        self.assertFalse(det2.get("has_audio_retention_days", False))
        self.assertNotIn("has_audio_retention_days", det2)

        # 2回目の後に clean_audio_retention_days_from_file を呼んでも不要な保存が発生しない
        with patch.object(cm, "save_app_settings", wraps=cm.save_app_settings) as mock_save:
            res = cm.clean_audio_retention_days_from_file()
            self.assertFalse(res)
            mock_save.assert_not_called()

    def test_a02_20_sequential_load_without_key_then_with_key(self):
        """テストB: 旧キー無し → 旧キー有りの連続読み込みで2回目に正しくTrueが設定されること"""
        data_without_key = {
            "input_device": "Mic_NoKey",
            "security": {"hmac_vault_initialized": True}
        }
        data_with_key = {
            "input_device": "Mic_WithKey",
            "audio_retention_days": 30,
            "security": {"hmac_vault_initialized": True}
        }

        cm = ConfigManager()

        # 1回目: 旧キーなし
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_without_key, f)
        _, _, det1 = cm.load_app_settings_with_status()
        self.assertFalse(det1.get("has_audio_retention_days", False))

        # 2回目: 旧キーあり
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_with_key, f)
        _, _, det2 = cm.load_app_settings_with_status()
        self.assertTrue(det2.get("has_audio_retention_days", False))

    def test_a02_21_preserve_existing_details_info(self):
        """テストC: detailsに他の情報が存在する場合、旧キー有無の更新後も他情報が維持されること"""
        cm = ConfigManager()
        # 既存details情報を設定
        cm._app_settings_details = {"custom_metric": 42, "source": "test_env"}

        data_without_key = {
            "input_device": "Mic_C",
            "security": {"hmac_vault_initialized": True}
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_without_key, f)

        _, _, det1 = cm.load_app_settings_with_status()
        # 他の情報が維持され、has_audio_retention_days は含まれない
        self.assertEqual(det1.get("custom_metric"), 42)
        self.assertEqual(det1.get("source"), "test_env")
        self.assertNotIn("has_audio_retention_days", det1)

        # 続いて旧キーありを読み込み
        data_with_key = {
            "input_device": "Mic_C",
            "audio_retention_days": 7,
            "security": {"hmac_vault_initialized": True}
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data_with_key, f)

        _, _, det2 = cm.load_app_settings_with_status()
        self.assertEqual(det2.get("custom_metric"), 42)
        self.assertEqual(det2.get("source"), "test_env")
        self.assertTrue(det2.get("has_audio_retention_days", False))




class TestAppSettingsStartupNotificationAndHmacCombinations(unittest.TestCase):
    """
    ISSUE-A02 起動時利用者通知およびHMACキー状態別動作検証 (Case A 〜 Case D)
    """
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_test_a02_notif_")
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

        self.settings_path = os.path.join(self.config_dir, "app_settings.json")

    def tearDown(self):
        patch.stopall()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _create_app_mock(self, status: str, details: dict, hmac_valid: bool = True):
        from main import MeSAPrototypeApp, VaultStatus
        app = MagicMock(spec=MeSAPrototypeApp)
        app._app_settings_anomaly_warned = False
        app.set_status = MagicMock()
        app.logger = MagicMock()

        cm = MagicMock()
        cm.get_app_settings_status.return_value = status
        cm.get_app_settings_details.return_value = details
        app.config_manager = cm

        vm = MagicMock()
        vm.is_transmission_permitted.return_value = hmac_valid
        app.vault_manager = vm
        app.vault_status = VaultStatus.HEALTHY if hmac_valid else VaultStatus.NOT_FOUND
        app.active_key = b"mock_key_bytes_123" if hmac_valid else None
        app.active_key_id = "test_key_01" if hmac_valid else None
        return app

    # ------------------------------------------------------------------
    # 1. Case A: CORRUPT + HMACキー正常 (通知あり、録音・送信可能、保存拒絶)
    # ------------------------------------------------------------------
    def test_case_a_corrupt_with_hmac_valid(self):
        from main import MeSAPrototypeApp
        details = {"backup_path": os.path.join(self.config_dir, "app_settings.json.corrupt_20261103_120000.bak")}
        app = self._create_app_mock(AppSettingsStatus.CORRUPT, details, hmac_valid=True)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)

            mock_warn.assert_called_once()
            args, kwargs = mock_warn.call_args
            title = args[0]
            message = args[1]
            self.assertEqual(title, "設定ファイル破損検知")
            self.assertIn("破損が検知されました", message)
            self.assertIn("元ファイルは削除・移動されずそのまま維持されています", message)
            self.assertIn("app_settings.json.corrupt_20261103_120000.bak", message)
            self.assertIn("通常の録音およびAI送信は利用可能です", message)
            app.set_status.assert_called_with(
                "⚠️ 設定ファイル破損検知: app_settings.json を退避しました (設定保存制限中)",
                level="error"
            )

    # ------------------------------------------------------------------
    # 2. Case B: CORRUPT + HMACキーなし (安全停止維持、録音・送信禁止、保存拒絶、自動生成なし)
    # ------------------------------------------------------------------
    def test_case_b_corrupt_with_hmac_missing(self):
        from main import MeSAPrototypeApp, VaultStatus
        details = {"backup_path": os.path.join(self.config_dir, "app_settings.json.corrupt_20261103_120000.bak")}
        app = self._create_app_mock(AppSettingsStatus.CORRUPT, details, hmac_valid=False)

        # evaluate_initial_setup_state は INDETERMINATE_INIT_STATE を返すこと
        with open(self.settings_path, "wb") as f:
            f.write(b'{"corrupt": json broken')
        kv = KeyringVaultManager()
        dec = kv.evaluate_initial_setup_state(self.config_dir, self.records_dir, keys_exist=False)
        self.assertEqual(dec, DetectionDecision.INDETERMINATE_INIT_STATE)
        self.assertNotEqual(dec, DetectionDecision.INITIAL_CLEAN_SETUP)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)

            mock_warn.assert_called_once()
            _, kwargs = mock_warn.call_args
            message = mock_warn.call_args[0][1]
            self.assertIn("安全のため新規録音およびAI送信も停止しています", message)
            self.assertNotIn("通常の録音およびAI送信は利用可能です", message)

    # ------------------------------------------------------------------
    # 3. Case C: IO_ERROR + HMACキー正常 (アクセスエラー通知、退避コピー非作成、録音・送信可能)
    # ------------------------------------------------------------------
    def test_case_c_io_error_with_hmac_valid(self):
        from main import MeSAPrototypeApp
        details = {"error": "Permission denied", "type": "PermissionError", "backup_path": None}
        app = self._create_app_mock(AppSettingsStatus.IO_ERROR, details, hmac_valid=True)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)

            mock_warn.assert_called_once()
            args = mock_warn.call_args[0]
            title = args[0]
            message = args[1]
            self.assertEqual(title, "設定ファイルアクセスエラー")
            self.assertIn("アクセスエラーが発生しました", message)
            self.assertIn("破損と断定できないため、退避コピーは作成していません", message)
            self.assertIn("通常の録音およびAI送信は利用可能です", message)
            app.set_status.assert_called_with(
                "⚠️ 設定ファイルアクセスエラー: app_settings.json 読込失敗 (設定保存制限中)",
                level="error"
            )

    # ------------------------------------------------------------------
    # 4. Case D: IO_ERROR + HMACキーなし (安全停止維持、録音・送信禁止、保存拒絶)
    # ------------------------------------------------------------------
    def test_case_d_io_error_with_hmac_missing(self):
        from main import MeSAPrototypeApp
        details = {"error": "Device I/O error", "type": "OSError", "backup_path": None}
        app = self._create_app_mock(AppSettingsStatus.IO_ERROR, details, hmac_valid=False)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)

            mock_warn.assert_called_once()
            message = mock_warn.call_args[0][1]
            self.assertIn("破損と断定できないため、退避コピーは作成していません", message)
            self.assertIn("安全のため新規録音およびAI送信も停止しています", message)

    # ------------------------------------------------------------------
    # 5. 同一起動中での重複表示抑止
    # ------------------------------------------------------------------
    def test_no_duplicate_warning_in_same_session(self):
        from main import MeSAPrototypeApp
        details = {"backup_path": "bak.bak"}
        app = self._create_app_mock(AppSettingsStatus.CORRUPT, details, hmac_valid=True)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            # 1回目 (force=True で表示)
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)
            self.assertEqual(mock_warn.call_count, 1)

            # 2回目 (通常呼び出し) -> _app_settings_anomaly_warned が True なので抑止
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=False)
            self.assertEqual(mock_warn.call_count, 1)

    # ------------------------------------------------------------------
    # 6. 正常設定ファイルでは警告が表示されないこと
    # ------------------------------------------------------------------
    def test_valid_settings_no_warning(self):
        from main import MeSAPrototypeApp
        app = self._create_app_mock(AppSettingsStatus.VALID, {}, hmac_valid=True)

        with patch("ctk_messagebox.show_warning") as mock_warn:
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)
            mock_warn.assert_not_called()

    # ------------------------------------------------------------------
    # 7. 警告表示後も Fail-Closed 状態が維持されること
    # ------------------------------------------------------------------
    def test_warning_dismissal_preserves_fail_closed(self):
        from main import MeSAPrototypeApp
        corrupt_bytes = b'{"corrupted": true'
        with open(self.settings_path, "wb") as f:
            f.write(corrupt_bytes)

        cm = ConfigManager()
        self.assertEqual(cm.get_app_settings_status(), AppSettingsStatus.CORRUPT)

        app = MagicMock(spec=MeSAPrototypeApp)
        app._app_settings_anomaly_warned = False
        app.config_manager = cm
        app.vault_manager = MagicMock()
        app.vault_status = MagicMock()
        app.active_key = b"key"

        with patch("ctk_messagebox.show_warning"):
            MeSAPrototypeApp._check_and_notify_app_settings_anomaly_on_startup(app, force=True)

        # 警告を閉じた後もステータスは CORRUPT のまま
        self.assertEqual(cm.get_app_settings_status(), AppSettingsStatus.CORRUPT)
        self.assertFalse(cm.is_app_settings_save_permitted())

        # 通常保存は拒絶されること
        with self.assertRaises(AppSettingsCorruptionError):
            cm.save_app_settings({"attempt": "overwrite"})

        with open(self.settings_path, "rb") as f:
            self.assertEqual(f.read(), corrupt_bytes)


if __name__ == "__main__":
    unittest.main()
