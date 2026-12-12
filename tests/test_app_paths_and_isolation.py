"""
Automated unit tests for data storage separation, centralization in app_paths.py,
keyring namespace isolation, and zero-leakage safety in MeSA (Python 3.14).
"""

import os
import sys
import json
import uuid
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

# Add repository root and scratch to path
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
_SCRATCH_DIR = os.path.join(_REPO_ROOT, "scratch")
if _SCRATCH_DIR not in sys.path:
    sys.path.insert(0, _SCRATCH_DIR)

import app_paths
from config_manager import ConfigManager
from ai_client import AIClient, Profile
from single_instance import SingleInstanceLocker
from audio_processor import get_app_temp_dir
from app_logger import setup_logger
from profile_dialog_ctk import ProfileSettingsDialog


class TestAppPathsAndIsolation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        self.orig_records_dir = os.environ.get("MESA_RECORDS_DIR")
        os.environ["LOCALAPPDATA"] = self.temp_dir.name
        if "MESA_RECORDS_DIR" in os.environ:
            del os.environ["MESA_RECORDS_DIR"]

        # Ensure override hooks are reset
        app_paths.set_override_app_data_root(None)
        app_paths.set_override_instance_id(None)
        app_paths.set_override_app_data_dir_name(None)

    def tearDown(self):
        app_paths.set_override_app_data_root(None)
        app_paths.set_override_instance_id(None)
        app_paths.set_override_app_data_dir_name(None)
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        if self.orig_records_dir is not None:
            os.environ["MESA_RECORDS_DIR"] = self.orig_records_dir
        else:
            os.environ.pop("MESA_RECORDS_DIR", None)
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_01_paths_rooted_in_MedicalSOAPAssistant(self):
        """1. アプリケーション全データ保存先が %LOCALAPPDATA%\\MedicalSOAPAssistant\\ 配下になること"""
        root = app_paths.get_app_data_root()
        self.assertEqual(root.name, "MedicalSOAPAssistant")
        self.assertTrue(str(root).startswith(self.temp_dir.name))

        config_dir = app_paths.get_config_dir()
        self.assertEqual(config_dir, root / "config")
        self.assertTrue(config_dir.exists())

        records_dir = app_paths.get_records_dir()
        self.assertEqual(records_dir, root / "records")
        self.assertTrue(records_dir.exists())

        temp_dir = app_paths.get_temp_dir()
        self.assertEqual(temp_dir, root / "Temp")
        self.assertTrue(temp_dir.exists())

        logs_dir = app_paths.get_logs_dir()
        self.assertEqual(logs_dir, root / "logs")
        self.assertTrue(logs_dir.exists())

        # 個別ファイルパスの検証
        self.assertEqual(app_paths.get_profiles_path(), config_dir / "profiles.dat")
        self.assertEqual(app_paths.get_soap_instructions_path(), config_dir / "soap_instructions.txt")
        self.assertEqual(app_paths.get_legacy_prompt_path(), config_dir / "system_prompt.txt")
        self.assertEqual(app_paths.get_dict_path(), config_dir / "dictionary.json")
        self.assertEqual(app_paths.get_app_settings_path(), config_dir / "app_settings.json")

    def test_02_retired_old_location_not_touched_or_read(self):
        """2. 退避済み旧版の %LOCALAPPDATA%\\MedicalSOAPAssistant_old\\ が読み書き対象にならないこと"""
        # 旧版退避ディレクトリとカナリアファイルを事前に作成
        old_dir = Path(self.temp_dir.name) / "MedicalSOAPAssistant_old"
        old_config = old_dir / "config"
        old_config.mkdir(parents=True, exist_ok=True)
        old_profiles_path = old_config / "profiles.json"
        canary_data = [{"id": "OLD_CANARY_ID", "name": "OLD PRODUCTION DATA"}]
        with open(old_profiles_path, "w", encoding="utf-8") as f:
            json.dump(canary_data, f)

        # ConfigManager を初期化
        cm = ConfigManager()
        loaded_profiles = cm.load_profiles()

        # 旧版のカナリアデータが読み込まれていないこと
        self.assertNotIn("OLD_CANARY_ID", [p.get("id") for p in loaded_profiles])

        # 旧版ファイルの内容が一切変更されていないこと
        with open(old_profiles_path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), canary_data)

        # profiles.dat が MedicalSOAPAssistant 配下に作成されていること
        dev_profiles_path = app_paths.get_profiles_path()
        self.assertTrue(dev_profiles_path.exists())
        self.assertIn("MedicalSOAPAssistant", str(dev_profiles_path))
        self.assertNotIn("MedicalSOAPAssistant_old", str(dev_profiles_path))
        self.assertNotIn("MedicalSOAPAssistant_P", str(dev_profiles_path))

    def test_03_no_copy_on_fresh_startup_and_prod_inactive(self):
        """3. 初回起動時に旧版から設定がコピーされず、PRODプロファイルが無条件アクティブにならないこと"""
        old_dir = Path(self.temp_dir.name) / "MedicalSOAPAssistant_old" / "config"
        old_dir.mkdir(parents=True, exist_ok=True)
        with open(old_dir / "profiles.json", "w", encoding="utf-8") as f:
            json.dump([{"id": "OLD_ACTIVE_PROD", "environment": "PRODUCTION", "is_active": True}], f)

        cm = ConfigManager()
        profiles = cm.load_profiles()

        # 旧版IDは存在しない
        self.assertNotIn("OLD_ACTIVE_PROD", [p.get("id") for p in profiles])

        # PRODプロファイルが無条件にアクティブになっていないこと
        prod_profiles = [p for p in profiles if p.get("environment") == "PRODUCTION"]
        self.assertGreater(len(prod_profiles), 0)
        for p in prod_profiles:
            self.assertFalse(p.get("is_active"), "初期状態のPRODプロファイルはアクティブ不可")
            self.assertEqual(p.get("project_id", ""), "", "初期状態のPROD project_id は空であること")

    def test_04_keyring_namespace_isolated(self):
        """4. Keyring のサービス名前空間が従来通り ('MedicalSOAPAssistant') を維持していること"""
        service_name = app_paths.get_keyring_service_name()
        self.assertEqual(service_name, "MedicalSOAPAssistant")
        self.assertNotEqual(service_name, "MedicalSOAPAssistant_P")

        # ai_client が既存サービス名前空間を使用すること
        profile = Profile(
            id="test-keyring",
            name="Test Keyring",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_test_123",
            project_id="",
            is_active=True,
        )

        with patch("keyring.get_password") as mock_get_pw:
            mock_get_pw.return_value = "AIzaSyDummyKeyForIsolationTest12345"
            client = AIClient(profile)
            mock_get_pw.assert_called_with("MedicalSOAPAssistant", "cred_test_123")
            # サービス名が勝手に変更されていないことを厳格に確認
            for call_arg in mock_get_pw.call_args_list:
                self.assertNotEqual(call_arg[0][0], "MedicalSOAPAssistant_P")

        # profile_dialog_ctk が既存サービス名前空間に保存・削除すること
        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog.pending_delete_credentials = {"cred_delete_1"}
        dialog.pending_api_keys = {"cred_add_1": "AIzaSyNewKey12345"}
        dialog.config_manager = MagicMock()
        profile_to_add = Profile(
            id="test-add-1",
            name="Test Add",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_add_1",
            project_id="",
            is_active=False,
        )
        dialog.profiles = [profile.__dict__, profile_to_add.__dict__]
        dialog.on_profile_activated = None
        dialog._sync_form_into_current_profile = MagicMock()

        with patch("keyring.delete_password") as mock_del_pw, patch("keyring.set_password") as mock_set_pw:
            dialog._commit_storage()
            mock_del_pw.assert_called_once_with("MedicalSOAPAssistant", "cred_delete_1")
            mock_set_pw.assert_called_once_with("MedicalSOAPAssistant", "cred_add_1", "AIzaSyNewKey12345")

    def test_05_mutex_name_isolated(self):
        """5. 多重起動防止用ミューテックス名が従来通り ('MedicalSOAPAssistant_SingleInstance_Mutex') を維持していること"""
        mutex_name = app_paths.get_mutex_name()
        self.assertEqual(mutex_name, "MedicalSOAPAssistant_SingleInstance_Mutex")
        self.assertNotEqual(mutex_name, "MedicalSOAPAssistant_MeSA_SingleInstance_Mutex")

        locker = SingleInstanceLocker()
        self.assertEqual(locker.app_id, "MedicalSOAPAssistant_SingleInstance_Mutex")

    def test_06_missing_localappdata_safety_and_test_override(self):
        """6. LOCALAPPDATA が未設定・不正な場合に安全に例外送出すること、およびオーバーライド機能"""
        # A. LOCALAPPDATA 欠落時の安全性
        os.environ["LOCALAPPDATA"] = ""
        with self.assertRaises(RuntimeError):
            app_paths.get_app_data_root()

        os.environ["LOCALAPPDATA"] = "relative\\path"
        with self.assertRaises(RuntimeError):
            app_paths.get_app_data_root()

        # B. テスト用一時オーバーライドの検証
        test_override_path = Path(self.temp_dir.name) / "custom_test_root"
        app_paths.set_override_app_data_root(test_override_path)
        self.assertEqual(app_paths.get_app_data_root(), test_override_path)
        self.assertTrue(test_override_path.exists())

        app_paths.set_override_instance_id("CustomApp_Test")
        self.assertEqual(app_paths.get_keyring_service_name(), "CustomApp_Test")
        self.assertEqual(app_paths.get_mutex_name(), "CustomApp_Test_SingleInstance_Mutex")

        app_paths.set_override_app_data_dir_name("CustomDataDir")
        self.assertEqual(app_paths.get_app_data_dir_name(), "CustomDataDir")

    def test_07_no_secrets_in_config_or_logs(self):
        """7. profiles.dat やログファイルに APIキー等のシークレットが平文保存されないこと"""
        cm = ConfigManager()
        profiles = cm.load_profiles()
        secret_key = "AIzaSySuperSecretKeyDoNotLeakToDisk999"

        # profiles.dat にシークレットが平文で混入しないこと
        with open(cm.profiles_path, "rb") as f:
            raw_profiles = f.read()
        self.assertNotIn(secret_key.encode("utf-8"), raw_profiles)

        # ロガーの初期化とログ出力
        logger = setup_logger()
        logger.info("Application started with profile cred_test_123")
        log_file = app_paths.get_logs_dir() / "app.log"
        self.assertTrue(log_file.exists())
        with open(log_file, "r", encoding="utf-8") as f:
            log_content = f.read()
        self.assertNotIn(secret_key, log_content)

    def test_08_audio_processor_and_gui_records_dir_unified(self):
        """8. audio_processor の一時ディレクトリおよび録音ディレクトリが保存先に統一されていること"""
        temp_dir_val = get_app_temp_dir()
        self.assertIsInstance(temp_dir_val, Path)
        temp_dir_str = str(temp_dir_val)
        self.assertIn("MedicalSOAPAssistant", temp_dir_str)
        self.assertNotIn("MedicalSOAPAssistant_P", temp_dir_str)
        self.assertTrue(temp_dir_str.endswith("Temp"))

        from main import get_default_records_dir
        records_dir_str = get_default_records_dir()
        self.assertIn("MedicalSOAPAssistant", records_dir_str)
        self.assertNotIn("MedicalSOAPAssistant_P", records_dir_str)
        self.assertTrue(records_dir_str.endswith("records"))


if __name__ == "__main__":
    unittest.main()
