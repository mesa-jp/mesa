"""
Unit and integration tests for storage_utils module (MeSA ISSUE-A01).
Covers:
- Normal cases: text, json, bytes, atomic replace, new file, format equivalence.
- Failure cases: write error, flush error, fsync error, close error, replace error, disk full, permission denied, unremovable temp file.
- Integration tests: save_profiles, save_dictionary, save_soap_instructions, save_app_settings, set_feature_upgrade_confirmed.
- Concurrency & Compatibility: thread serialization, marker preservation, format integrity.
"""

import os
import builtins
import json
import errno
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from storage_utils import (
    atomic_write_bytes,
    atomic_write_text,
    atomic_write_json,
    get_file_lock,
)
from config_manager import ConfigManager, ProfileSecurityError
from key_vault_manager import KeyringVaultManager


class TestStorageUtils(unittest.TestCase):
    """Test suite for storage_utils and related config/vault integrations."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_storage_test_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # -------------------------------------------------------------------------
    # 7.1 正常系テスト
    # -------------------------------------------------------------------------

    def test_01_save_text_success(self):
        """テキストファイルを正しく保存でき、一時ファイルが残留しないこと"""
        path = os.path.join(self.temp_dir, "test.txt")
        text = "医療アシスタント用のプロンプト本文\n日本語テスト\n"
        atomic_write_text(path, text, encoding="utf-8")

        self.assertTrue(os.path.exists(path))
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), text)

        # 一時ファイル (.tmp) がディレクトリに残留していないこと
        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["test.txt"])

    def test_02_save_json_roundtrip(self):
        """JSONファイルを正しく保存・再読込でき、データ構造とUTF-8日本語が保持されること"""
        path = os.path.join(self.temp_dir, "test.json")
        data = {
            "hospital_name": "中央総合病院",
            "active": True,
            "count": 42,
            "nested": {"key": "値", "list": [1, 2, "項目"]},
        }
        atomic_write_json(path, data, indent=2, ensure_ascii=False)

        self.assertTrue(os.path.exists(path))
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        self.assertEqual(loaded, data)

        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["test.json"])

    def test_03_save_bytes_success(self):
        """バイナリデータを正しく保存でき、データが完全一致すること"""
        path = os.path.join(self.temp_dir, "test.bin")
        raw_bytes = b"MESA_DAT\x01\x00\xFF\xAA\x55BINARY_ENCRYPTED_PAYLOAD_TEST"
        atomic_write_bytes(path, raw_bytes)

        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), raw_bytes)

        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["test.bin"])

    def test_04_replace_existing_file(self):
        """既存ファイルが存在する場合、新しい内容へ正常に置き換えられること"""
        path = os.path.join(self.temp_dir, "overwrite.txt")
        atomic_write_text(path, "ORIGINAL CONTENT")
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL CONTENT")

        atomic_write_text(path, "REPLACED NEW CONTENT")
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "REPLACED NEW CONTENT")

        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["overwrite.txt"])

    def test_05_create_new_in_nonexistent_dir(self):
        """保存先親ディレクトリが存在しない場合も正常に自動作成して保存できること"""
        nested_dir = os.path.join(self.temp_dir, "sub", "dir", "level")
        path = os.path.join(nested_dir, "nested.json")

        self.assertFalse(os.path.exists(nested_dir))
        atomic_write_json(path, {"created": True})

        self.assertTrue(os.path.exists(path))
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"created": True})

    def test_06_format_equivalence_with_legacy(self):
        """JSONフォーマット（indent=2, ensure_ascii=False）が従来の保存結果と完全一致すること"""
        path = os.path.join(self.temp_dir, "equiv.json")
        data = {"title": "処方指示", "items": ["ロキソニン", "ムコスタ"]}

        # 従来の保存方法
        legacy_bytes = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")

        # atomic_write_json
        atomic_write_json(path, data)
        with open(path, "rb") as f:
            atomic_bytes = f.read()

        # 改行コードの差異を除き一致すること
        self.assertEqual(atomic_bytes.decode("utf-8").replace("\r\n", "\n"),
                         legacy_bytes.decode("utf-8").replace("\r\n", "\n"))

    # -------------------------------------------------------------------------
    # 7.2 失敗系テスト（元ファイル保護と一時ファイル後始末）
    # -------------------------------------------------------------------------

    def test_07_failure_during_write_cleans_up_and_preserves_orig(self):
        """書き込み途中で例外発生時、元ファイルが保護され一時ファイルが削除されること"""
        path = os.path.join(self.temp_dir, "fail_write.txt")
        atomic_write_text(path, "ORIGINAL INTACT")

        # json.dump がシリアライズ不可オブジェクトで TypeError を起こす場合を模擬
        class Unserializable:
            pass

        with self.assertRaises(TypeError):
            atomic_write_json(path, {"bad": Unserializable()})

        # 元ファイルの内容が改変されていないこと
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL INTACT")

        # ディレクトリ内に一時ファイルが残っていないこと
        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["fail_write.txt"])

    def test_08_failure_flush_cleans_up_and_preserves_orig(self):
        """flush() 失敗時、元ファイルが保護され一時ファイルが削除されること"""
        path = os.path.join(self.temp_dir, "fail_flush.txt")
        atomic_write_text(path, "ORIGINAL INTACT")

        orig_open = builtins.open

        class FailingFlushFile:
            def __init__(self, real_file):
                self._f = real_file
            def write(self, *a, **k):
                return self._f.write(*a, **k)
            def flush(self):
                raise OSError("Flush I/O error")
            def fileno(self):
                return self._f.fileno()
            def close(self):
                return self._f.close()
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                self._f.close()

        def mock_open(*args, **kwargs):
            real_f = orig_open(*args, **kwargs)
            return FailingFlushFile(real_f)

        with patch("builtins.open", side_effect=mock_open):
            with self.assertRaises(OSError) as ctx:
                atomic_write_text(path, "NEW FAILING CONTENT")
            self.assertIn("Flush I/O error", str(ctx.exception))

        # 元ファイル保護
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL INTACT")
        # 一時ファイル後始末
        self.assertEqual(os.listdir(self.temp_dir), ["fail_flush.txt"])

    def test_09_failure_fsync_cleans_up_and_preserves_orig(self):
        """fsync() 失敗時、置換は実行されず元ファイルが保護され一時ファイルが削除されること"""
        path = os.path.join(self.temp_dir, "fail_fsync.txt")
        atomic_write_text(path, "ORIGINAL INTACT")

        with patch("os.fsync", side_effect=OSError(errno.EIO, "Fsync device failure")):
            with self.assertRaises(OSError) as ctx:
                atomic_write_text(path, "NEW FAILING CONTENT")
            self.assertEqual(ctx.exception.errno, errno.EIO)

        # 元ファイル保護
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL INTACT")
        # 一時ファイル後始末
        self.assertEqual(os.listdir(self.temp_dir), ["fail_fsync.txt"])

    def test_10_failure_close_cleans_up_and_preserves_orig(self):
        """クローズ処理でエラー発生時、例外が上位に通知され元ファイルが保護されること"""
        path = os.path.join(self.temp_dir, "fail_close.txt")
        atomic_write_text(path, "ORIGINAL INTACT")

        orig_open = builtins.open

        class FailingCloseFile:
            def __init__(self, real_file):
                self._f = real_file
            def write(self, *a, **k):
                return self._f.write(*a, **k)
            def flush(self):
                return self._f.flush()
            def fileno(self):
                return self._f.fileno()
            def close(self):
                self._f.close()
                raise OSError("Close error")
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                self.close()

        def mock_open(*args, **kwargs):
            real_f = orig_open(*args, **kwargs)
            return FailingCloseFile(real_f)

        with patch("builtins.open", side_effect=mock_open):
            with self.assertRaises(OSError) as ctx:
                atomic_write_text(path, "NEW FAILING CONTENT")
            self.assertIn("Close error", str(ctx.exception))

        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL INTACT")
        self.assertEqual(os.listdir(self.temp_dir), ["fail_close.txt"])

    def test_11_failure_replace_cleans_up_and_preserves_orig(self):
        """os.replace() 失敗時、元ファイルが保護され一時ファイルが削除されること"""
        path = os.path.join(self.temp_dir, "fail_replace.txt")
        atomic_write_text(path, "ORIGINAL INTACT")

        with patch("os.replace", side_effect=PermissionError("Locked file cannot be replaced")):
            with self.assertRaises(PermissionError):
                atomic_write_text(path, "NEW FAILING CONTENT")

        # 元ファイル保護
        with open(path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "ORIGINAL INTACT")
        # 一時ファイル後始末
        self.assertEqual(os.listdir(self.temp_dir), ["fail_replace.txt"])

    def test_12_failure_disk_full_enospc_cleans_up(self):
        """ディスク容量不足 (ENOSPC) を模擬した書き込みエラー時、安全に一時ファイルが削除されること"""
        path = os.path.join(self.temp_dir, "disk_full.txt")

        orig_open = builtins.open

        class DiskFullWriter:
            def __init__(self, real_file):
                self._f = real_file
            def write(self, *a, **k):
                raise OSError(errno.ENOSPC, "No space left on device")
            def flush(self):
                return self._f.flush()
            def fileno(self):
                return self._f.fileno()
            def close(self):
                return self._f.close()
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                self._f.close()

        def mock_open(*args, **kwargs):
            real_f = orig_open(*args, **kwargs)
            return DiskFullWriter(real_f)

        with patch("builtins.open", side_effect=mock_open):
            with self.assertRaises(OSError) as ctx:
                atomic_write_text(path, "SOME CONTENT")
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)

        # 不完全な正式ファイルが作られていないこと
        self.assertFalse(os.path.exists(path))
        # 一時ファイルもクリーンアップされていること
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_13_failure_permission_denied_cleans_up(self):
        """保存先ディレクトリへのアクセス拒否時、例外が上位に通知され中途半端なファイルが残らないこと"""
        read_only_dir = os.path.join(self.temp_dir, "no_access")
        os.makedirs(read_only_dir, exist_ok=True)
        path = os.path.join(read_only_dir, "denied.txt")

        with patch("builtins.open", side_effect=PermissionError("Access denied")):
            with self.assertRaises(PermissionError):
                atomic_write_text(path, "CONTENT")

        self.assertFalse(os.path.exists(path))
        self.assertEqual(os.listdir(read_only_dir), [])

    def test_14_failure_cleanup_unremovable_tmp_logs_and_raises(self):
        """一時ファイルの削除に失敗した場合でも、警告ログが記録され元の例外が上位へ伝播すること"""
        path = os.path.join(self.temp_dir, "unremovable.txt")

        with patch("os.fsync", side_effect=OSError("Primary fsync failure")), \
             patch("os.remove", side_effect=PermissionError("Cannot remove temp file")), \
             patch("storage_utils.logger.warning") as mock_warn:

            with self.assertRaises(OSError) as ctx:
                atomic_write_text(path, "CONTENT")

            # 主エラー（fsync failure）が上位に伝播していること
            self.assertIn("Primary fsync failure", str(ctx.exception))
            # クリーンアップ失敗がログに記録されていること
            mock_warn.assert_called_once()
            self.assertIn("一時ファイル", mock_warn.call_args[0][0])
            self.assertIn("後始末に失敗しました", mock_warn.call_args[0][0])

    # -------------------------------------------------------------------------
    # 7.3 既存保存処理との統合テスト
    # -------------------------------------------------------------------------

    def test_15_integration_save_profiles_success_and_failure(self):
        """ConfigManager.save_profiles() が正常にDPAPI保存でき、例外時は ProfileSecurityError を送出すること"""
        cm = ConfigManager()
        cm.config_dir = self.temp_dir
        cm.profiles_path = os.path.join(self.temp_dir, "profiles.dat")

        valid_profiles = [{
            "id": "p001",
            "name": "TEST AI Studio",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_test_001",
        }]

        # 正常保存
        cm.save_profiles(valid_profiles)
        self.assertTrue(os.path.exists(cm.profiles_path))
        loaded = cm.load_profiles()
        self.assertEqual(loaded[0]["name"], "TEST AI Studio")

        # 失敗系：atomic_write_bytes 失敗時に ProfileSecurityError が送出されること
        with patch("config_manager.atomic_write_bytes", side_effect=OSError("Disk write error")):
            with self.assertRaises(ProfileSecurityError) as ctx:
                cm.save_profiles(valid_profiles)
            self.assertIn("アトミック保存に失敗しました", str(ctx.exception))

    def test_16_integration_save_dictionary_success_and_failure(self):
        """ConfigManager.save_dictionary() が正常保存でき、失敗時は RuntimeError を送出すること"""
        cm = ConfigManager()
        cm.config_dir = self.temp_dir
        cm.dict_path = os.path.join(self.temp_dir, "dictionary.json")

        dict_data = {
            "enabled": True,
            "instruction": "補助指示テスト",
            "terms": ["アムロジピン", "メトホルミン"],
        }

        # 正常保存
        cm.save_dictionary(dict_data)
        self.assertTrue(os.path.exists(cm.dict_path))
        loaded = cm.load_dictionary()
        self.assertEqual(loaded["terms"], ["アムロジピン", "メトホルミン"])

        # 失敗系：atomic_write_json 失敗時に RuntimeError が送出されること
        with patch("config_manager.atomic_write_json", side_effect=OSError("Disk failure")):
            with self.assertRaises(RuntimeError) as ctx:
                cm.save_dictionary(dict_data)
            self.assertIn("保存に失敗しました", str(ctx.exception))

    def test_17_integration_save_soap_instructions_success_and_failure(self):
        """ConfigManager.save_soap_instructions() が正常保存でき、失敗時は例外が伝播すること"""
        cm = ConfigManager()
        cm.config_dir = self.temp_dir
        cm.soap_instructions_path = os.path.join(self.temp_dir, "soap_instructions.txt")

        custom_text = "あなたは優秀なSOAP作成アシスタントです。\nS) 主訴\nO) 検査"
        cm.save_soap_instructions(custom_text)
        self.assertEqual(cm.load_soap_instructions(), custom_text)

        # 失敗系：atomic_write_text 失敗時に OSError が伝播すること
        with patch("config_manager.atomic_write_text", side_effect=OSError("Permission denied")):
            with self.assertRaises(OSError):
                cm.save_soap_instructions("NEW FAILING TEXT")

        # 元ファイル保護
        self.assertEqual(cm.load_soap_instructions(), custom_text)

    def test_18_integration_save_app_settings_success_and_failure(self):
        """ConfigManager.save_app_settings() が正常保存でき、設定値が保護されること"""
        cm = ConfigManager()
        cm.config_dir = self.temp_dir
        cm.app_settings_path = os.path.join(self.temp_dir, "app_settings.json")

        settings_data = {
            "input_device": "マイク1",
            "input_hostapi": "WASAPI",
            "include_consultation_time": False,
        }
        cm.save_app_settings(settings_data)
        loaded = cm.load_app_settings()
        self.assertEqual(loaded["input_device"], "マイク1")
        self.assertFalse(loaded["include_consultation_time"])

        # 失敗系：atomic_write_json 失敗時に OSError が伝播し、元ファイルが保護されること
        with patch("config_manager.atomic_write_json", side_effect=OSError("Disk full")):
            with self.assertRaises(OSError):
                cm.save_app_settings({"input_device": "壊れた設定"})

        self.assertEqual(cm.load_app_settings()["input_device"], "マイク1")

    def test_19_integration_set_feature_upgrade_confirmed_and_marker_retention(self):
        """KeyVaultManager.set_feature_upgrade_confirmed() が正常動作し、既存設定とsecurityマーカーを保持すること"""
        kvm = KeyringVaultManager()
        settings_path = os.path.join(self.temp_dir, "app_settings.json")

        # 既存のマイク設定が存在する状態
        initial_data = {
            "input_device": "Realtek Audio",
            "include_consultation_time": True,
        }
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(initial_data, f, indent=2, ensure_ascii=False)

        # 初回導入承認を実行
        kvm.set_feature_upgrade_confirmed(self.temp_dir)

        # 保存後のファイルを検証
        with open(settings_path, "r", encoding="utf-8") as f:
            saved = json.load(f)

        # 既存のマイク設定が欠落せず保持されていること
        self.assertEqual(saved["input_device"], "Realtek Audio")
        self.assertTrue(saved["include_consultation_time"])

        # security マーカーが正常に記録されていること
        self.assertIn("security", saved)
        self.assertTrue(saved["security"]["hmac_vault_initialized"])
        self.assertIn("vault_initialized_at", saved["security"])

        # 一時ファイルが残っていないこと
        files = os.listdir(self.temp_dir)
        self.assertEqual(files, ["app_settings.json"])

    # -------------------------------------------------------------------------
    # 7.4 互換性および並行排他テスト
    # -------------------------------------------------------------------------

    def test_20_concurrent_updates_app_settings_serialized(self):
        """複数スレッドから同一設定ファイルへの並行書き込みが排他制御されデータ破損しないこと"""
        import threading

        path = os.path.join(self.temp_dir, "concurrent.json")
        atomic_write_json(path, {"counter": 0})

        errors = []

        def worker(worker_id):
            try:
                for _ in range(10):
                    with get_file_lock(path):
                        with open(path, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        data["counter"] += 1
                        atomic_write_json(path, data)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        with open(path, "r", encoding="utf-8") as f:
            final_data = json.load(f)
        self.assertEqual(final_data["counter"], 50)

    def test_21_compatibility_roundtrip_all_setting_files(self):
        """全4種類の設定ファイル（profiles, dictionary, soap_instructions, app_settings）の互換性を検証"""
        target_dir = os.path.join(self.temp_dir, "compat_config")
        os.makedirs(target_dir, exist_ok=True)

        cm = ConfigManager()
        cm.config_dir = target_dir
        cm.profiles_path = os.path.join(target_dir, "profiles.dat")
        cm.dict_path = os.path.join(target_dir, "dictionary.json")
        cm.soap_instructions_path = os.path.join(target_dir, "soap_instructions.txt")
        cm.app_settings_path = os.path.join(target_dir, "app_settings.json")

        # 1. profiles.dat
        profiles = [{
            "id": "p_compat",
            "name": "TEST AI Studio Compat",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.5-flash-lite",
            "region": "",
            "auth_type": "api_key",
            "credential_ref": "cred_test_compat",
        }]
        cm.save_profiles(profiles)
        self.assertEqual(cm.load_profiles()[0]["id"], "p_compat")

        # 2. dictionary.json
        dictionary = {
            "enabled": True,
            "instruction": "標準補助指示",
            "terms": ["カロナール", "ロキソニン"],
        }
        cm.save_dictionary(dictionary)
        self.assertEqual(cm.load_dictionary()["terms"], ["カロナール", "ロキソニン"])

        # 3. soap_instructions.txt
        cm.save_soap_instructions("SOAP 指示文互換性テスト")
        self.assertEqual(cm.load_soap_instructions(), "SOAP 指示文互換性テスト")

        # 4. app_settings.json
        settings = {
            "input_device": "マイク互換性",
            "security": {"hmac_vault_initialized": True},
        }
        cm.save_app_settings(settings)
        self.assertEqual(cm.load_app_settings()["input_device"], "マイク互換性")

        # 一時ファイルが一切残っていないこと
        files = set(os.listdir(target_dir))
        expected_files = {"profiles.dat", "dictionary.json", "soap_instructions.txt", "app_settings.json"}
        self.assertEqual(files, expected_files)


if __name__ == "__main__":
    unittest.main()
