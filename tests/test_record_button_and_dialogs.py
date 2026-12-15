import unittest
from unittest.mock import MagicMock, patch
import customtkinter as ctk

# Ensure headless test mode
import os
os.environ["MESA_TEST_MODE"] = "1"

from main import MeSAPrototypeApp, Profile


class TestRecordButtonAndDialogs(unittest.TestCase):
    def setUp(self):
        # Create minimal app instance with mocks
        self.root = ctk.CTk()
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_record_button_state_not_ready_unconfigured(self):
        """プロファイル未設定時は「⚠️ 録音不可（クリックで確認）」となり、クリックでダイアログが出る"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.btn_start_record = ctk.CTkButton(self.root)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.current_env = "UNCONFIGURED"
        app.get_active_profile = MagicMock(return_value=None)
        app.is_recording = False
        app._show_error_dialog = MagicMock()
        app.set_status = MagicMock()
        app.has_unsaved_soap = False

        app._update_record_button_state()

        # ボタンの表示が「⚠️ 録音不可（クリックで確認）」になっていること
        self.assertEqual(app.btn_start_record.cget("text"), "⚠️ 録音不可（クリックで確認）")
        self.assertEqual(app.btn_start_record.cget("fg_color"), "#fff3e0")
        self.assertEqual(app.btn_start_record.cget("text_color"), "#e65100")

        # クリック時 (on_record_start) にエラーダイアログ (#2) が表示されること
        app._on_record_start()
        app._show_error_dialog.assert_called_once()
        title, msg = app._show_error_dialog.call_args[0]
        self.assertEqual(title, "録音開始エラー (接続環境未設定)")
        self.assertIn("現在の接続環境（テストまたは本番）が特定できません。", msg)

    def test_record_button_state_ready(self):
        """全ての前提条件が満たされている場合は「● 録音開始」となる"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.btn_start_record = ctk.CTkButton(self.root)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.current_env = "TEST"
        test_profile = Profile(
            id="p_test",
            name="Test Profile",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="cred_1",
            api_verification_status="verified",
        )
        app.get_active_profile = MagicMock(return_value=test_profile)
        app.vault_manager = MagicMock()
        app.vault_manager.is_transmission_permitted.return_value = True
        app.vault_status = MagicMock(value="HEALTHY")
        app.active_key = b"dummy_key"
        app.active_key_info = {"version": 1}
        app.is_recording = False

        with patch("keyring.get_password", return_value="dummy_api_key"):
            app._update_record_button_state()

            # ボタンの表示が「● 録音開始」になっていること
            self.assertEqual(app.btn_start_record.cget("text"), "● 録音開始")
            self.assertEqual(app.btn_start_record.cget("fg_color"), "#ffebee")
            self.assertEqual(app.btn_start_record.cget("text_color"), "#b71c1c")

    def test_dialog_4_dynamic_env_order(self):
        """#4 環境不整合の表示が動的に（本番）/（テスト）と切り替わることを確認"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})

        # ケースA: システム環境が TEST、プロファイル環境が PRODUCTION
        app.current_env = "TEST"
        profile_prod = Profile(
            id="p1",
            name="P1",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="m",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
        )
        app.get_active_profile = MagicMock(return_value=profile_prod)
        is_ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertIn("選択されたプロファイルの環境（本番）と、現在のシステム環境（テスト）が一致しません。", msg)

        # ケースB: システム環境が PRODUCTION、プロファイル環境が TEST
        app.current_env = "PRODUCTION"
        profile_test = Profile(
            id="p2",
            name="P2",
            environment="TEST",
            provider="google_ai_studio",
            model="m",
            region="asia-northeast1",
            auth_type="api_key",
            credential_ref="",
        )
        app.get_active_profile = MagicMock(return_value=profile_test)
        is_ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(is_ready)
        self.assertIn("選択されたプロファイルの環境（テスト）と、現在のシステム環境（本番）が一致しません。", msg)

    def test_preflight_checks_unified(self):
        """統合された各エラーダイアログ (#7, #8, #9, #10, #11) の動作を検証"""
        app = MeSAPrototypeApp.__new__(MeSAPrototypeApp)
        app.config_manager = MagicMock()
        app.config_manager.load_profiles_with_status.return_value = ([], "ok", {})
        app.vault_manager = MagicMock()
        app.vault_manager.is_transmission_permitted.return_value = True
        app.vault_status = MagicMock(value="HEALTHY")
        app.active_key = b"key"
        app.active_key_info = {"v": 1}

        # 1. モデル未設定 (#10 - 全環境共通)
        app.current_env = "PRODUCTION"
        no_model_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=no_model_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (モデル未設定)")

        # 2. 本番認証設定不正 (#7)
        bad_auth_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="ref", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=bad_auth_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (本番環境認証設定不正)")
        self.assertIn("本番環境では ADC 認証のみが許可されています", msg)
        self.assertNotIn("(PRODUCTION)", msg)

        # 3. 本番リージョン制限違反 (#8)
        bad_region_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="us-central1", auth_type="adc", credential_ref="", project_id="prj"
        )
        app.get_active_profile = MagicMock(return_value=bad_region_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (リージョン制限違反)")
        self.assertIn("本番環境のリージョンは国内のみ許可されています", msg)
        self.assertIn("国内リージョン：asia-northeast1：東京、asia-northeast2：大阪", msg)
        self.assertNotIn("現在の国内リージョン", msg)
        self.assertIn("現在の設定値: us-central1", msg)

        # 4. プロジェクトID未設定 (#9 - Vertex AI共通)
        no_prj_p = Profile(
            id="p", name="P", environment="TEST", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id=""
        )
        app.current_env = "TEST"
        app.get_active_profile = MagicMock(return_value=no_prj_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (プロジェクトID未設定)")
        self.assertIn("Vertex AI では Google Cloud プロジェクトID の設定が必須です", msg)

        # 5. ADC/Keyring の不要なライブ認証確認が録音開始時に呼ばれないことの検証
        valid_prj_p = Profile(
            id="p", name="P", environment="PRODUCTION", provider="vertex_ai", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="adc", credential_ref="", project_id="my-gcp-project"
        )
        app.current_env = "PRODUCTION"
        app.get_active_profile = MagicMock(return_value=valid_prj_p)
        with patch("google.auth.default", side_effect=AssertionError("google.auth.default must not be called at recording start")):
            ready, title, msg, _ = app._check_recording_readiness()
            self.assertTrue(ready)
            self.assertEqual(title, "")

        # 6. Google AI Studio プロファイルで credential_ref なしの場合は拒否
        no_ref_p = Profile(
            id="p_test", name="PT", environment="TEST", provider="google_ai_studio", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="", project_id=""
        )
        app.current_env = "TEST"
        app.get_active_profile = MagicMock(return_value=no_ref_p)
        ready, title, msg, _ = app._check_recording_readiness()
        self.assertFalse(ready)
        self.assertEqual(title, "録音開始エラー (APIキー未設定)")

        # 7. Google AI Studio プロファイルで credential_ref ありの場合は keyring.get_password を呼ばずに許可
        valid_ref_p = Profile(
            id="p_test2", name="PT2", environment="TEST", provider="google_ai_studio", model="gemini-2.5-flash",
            region="asia-northeast1", auth_type="api_key", credential_ref="valid_uuid_ref", project_id=""
        )
        app.get_active_profile = MagicMock(return_value=valid_ref_p)
        with patch("keyring.get_password", side_effect=AssertionError("keyring.get_password must not be called at recording start")):
            ready, title, msg, _ = app._check_recording_readiness()
            self.assertTrue(ready)
            self.assertEqual(title, "")


if __name__ == "__main__":
    unittest.main()
