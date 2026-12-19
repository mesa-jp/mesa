"""
MeSA Open Beta (OB-MT-01): モデル一覧カタログ、temperature 出し分け、実処理モデル確認・不一致警告の単体テスト
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ["MESA_TEST_MODE"] = "1"

import customtkinter as ctk
from google.genai import errors

from ai_client import AIClient, Profile
from audio_processor import AudioProcessor
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from config_manager import ConfigManager
from key_vault_manager import VaultStatus
from main import MeSAPrototypeApp
from model_catalog import (
    compare_configured_and_actual_model,
    extract_model_version,
    get_provider_model_candidates,
    get_verified_models_note,
    load_model_catalog_with_status,
    resolve_temperature_for_model,
)
from profile_dialog_ctk import EditableModelComboBox, ProfileSettingsDialog
from safe_wave_writer import SafeWaveWriter


class DummyValidator:
    def validate_in_memory(self, raw_bytes, filename=None, is_external=False):
        return (
            ProvenanceStatus.VERIFIED_TEST,
            {
                "verified_pcm": b"\x00\x00" * 16000,
                "samplerate": 16000,
                "channels": 1,
            },
        )

    def is_transmission_permitted(self, status, current_env="TEST", is_external=False, user_consented=True):
        return True


class TestOBMT01ModelCatalogAndMismatch(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_ob_mt01_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir
        self.records_dir = os.path.join(self.temp_dir, "records")
        os.makedirs(self.records_dir, exist_ok=True)
        self.test_wav = os.path.join(self.records_dir, "20261211_100000_TEST_mt01.wav")
        writer = SafeWaveWriter(self.test_wav)
        writer.write_frames(b"\x00\x00" * 1600)
        writer.close(env="TEST", key_info={"hmac_key": b"\x01" * 32, "key_id": b"\x02" * 8})
        self.validator = DummyValidator()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        elif "LOCALAPPDATA" in os.environ:
            del os.environ["LOCALAPPDATA"]
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. model_catalog.py の読み込み・temperature 判定・比較ロジック
    # ------------------------------------------------------------------

    def test_01_catalog_load_ok_missing_and_corrupt(self):
        """model_catalog.json の正常・欠損・破損を正確に判定すること"""
        data, status, _ = load_model_catalog_with_status()
        self.assertEqual(status, "ok")
        self.assertEqual(
            get_provider_model_candidates("google_ai_studio", data),
            ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"],
        )
        self.assertEqual(
            get_provider_model_candidates("vertex_ai", data),
            ["gemini-3.5-flash", "gemini-3.8-flash"],
        )

        missing_path = os.path.join(self.temp_dir, "missing_catalog.json")
        _, st_missing, _ = load_model_catalog_with_status(missing_path)
        self.assertEqual(st_missing, "missing")

        corrupt_path = os.path.join(self.temp_dir, "corrupt_catalog.json")
        with open(corrupt_path, "w", encoding="utf-8") as f:
            f.write("{invalid json")
        _, st_corrupt, _ = load_model_catalog_with_status(corrupt_path)
        self.assertEqual(st_corrupt, "corrupt")

        bad_schema_path = os.path.join(self.temp_dir, "bad_schema.json")
        with open(bad_schema_path, "w", encoding="utf-8") as f:
            f.write('{"providers": {}, "models": {"gemini-3.5-flash": {"send_temperature": "yes"}}}')
        _, st_bad, _ = load_model_catalog_with_status(bad_schema_path)
        self.assertEqual(st_bad, "corrupt")

    def test_02_resolve_temperature_rules(self):
        """3.5以下=0.0、3.6以上=None、未記載モデル=None、カタログ異常=None となること"""
        data, status, _ = load_model_catalog_with_status()

        self.assertEqual(resolve_temperature_for_model("gemini-3.5-flash", data, status), (0.0, "listed_send"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.5-flash-001", data, status), (0.0, "listed_send"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.6-flash", data, status), (None, "listed_omit"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.8-flash", data, status), (None, "listed_omit"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.9-flash", data, status), (None, "unlisted_omit"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.5-flash", data, "missing"), (None, "catalog_unavailable"))
        self.assertEqual(resolve_temperature_for_model("gemini-3.5-flash", data, "corrupt"), (None, "catalog_unavailable"))

    def test_03_extract_and_compare_model_version(self):
        """model_version の抽出と一致・不一致・未確認の比較判定を確認"""
        resp_match = MagicMock(model_version="models/gemini-3.5-flash-001")
        actual = extract_model_version(resp_match)
        self.assertEqual(actual, "gemini-3.5-flash-001")
        self.assertEqual(compare_configured_and_actual_model("gemini-3.5-flash", actual), "match")

        resp_mismatch = MagicMock(model_version="gemini-3.6-flash")
        actual_mm = extract_model_version(resp_mismatch)
        self.assertEqual(compare_configured_and_actual_model("gemini-3.5-flash", actual_mm), "mismatch")

        resp_mock_attr = MagicMock()
        self.assertIsNone(extract_model_version(resp_mock_attr))
        self.assertEqual(compare_configured_and_actual_model("gemini-3.5-flash", None), "unconfirmed")

    # ------------------------------------------------------------------
    # 2. AudioProcessor: temperature 送信切替 & HTTP 400 temperature エラー
    # ------------------------------------------------------------------

    def test_04_audio_processor_omits_temperature_for_36_and_unlisted_models(self):
        """3.6 や未記載モデル送信時は GenerateContentConfig.temperature が None になり、3.5 では 0.0 になること"""
        for model_id, expected_temp, expected_reason in [
            ("gemini-3.5-flash", 0.0, "listed_send"),
            ("gemini-3.6-flash", None, "listed_omit"),
            ("gemini-3.9-custom", None, "unlisted_omit"),
        ]:
            with self.subTest(model=model_id):
                mock_client = MagicMock()
                mock_client.profile.model = model_id
                mock_resp = MagicMock(
                    text="## S\n頭痛\n## O\n特記なし",
                    candidates=[MagicMock(finish_reason="STOP")],
                    model_version=model_id,
                )
                mock_client.client.models.generate_content.return_value = mock_resp

                processor = AudioProcessor(mock_client)
                res = processor.process_audio(
                    self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True
                )
                self.assertTrue(res["success"])
                self.assertEqual(res["actual_model"], model_id)
                self.assertEqual(res["model_match_status"], "match")
                self.assertEqual(res["temperature_sent"], expected_temp)
                self.assertEqual(res["temperature_reason"], expected_reason)
                cfg = mock_client.client.models.generate_content.call_args[1]["config"]
                self.assertEqual(cfg.temperature, expected_temp)

    def test_05_audio_processor_temperature_400_error_returns_specific_code(self):
        """temperature=0.0 送信時に HTTP 400 (temperature unsupported) となった場合、専用エラーを返し元音声を保持"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-3.5-flash"
        err_400 = errors.ClientError(
            400, {"error": {"message": "Unknown name \"temperature\" or parameter not supported for this model"}}
        )
        mock_client.client.models.generate_content.side_effect = err_400

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(
            self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True
        )

        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "TEMPERATURE_UNSUPPORTED")
        self.assertEqual(res["status_code"], 400)
        self.assertIn("temperature", res["detail"])
        self.assertIn("gemini-3.6-flash", res["detail"])
        self.assertTrue(os.path.exists(self.test_wav))

    # ------------------------------------------------------------------
    # 3. AIClient.test_connection: 実処理モデル返却と temperature 400 エラー
    # ------------------------------------------------------------------

    def test_06_ai_client_test_connection_detects_mismatch_and_temp_400(self):
        """test_connection が不一致 (3.5 -> 3.6) と temperature 非対応 400 エラーを検出すること"""
        prof = Profile(
            id="t1", name="TEST AI Studio", environment="TEST", provider="google_ai_studio",
            model="gemini-3.5-flash", region="", auth_type="api_key", credential_ref="cred_t1",
        )
        with patch("ai_client.genai.Client") as mock_cls:
            mock_inst = MagicMock()
            mock_inst.models.generate_content.return_value = MagicMock(text="hi", model_version="gemini-3.6-flash")
            mock_cls.return_value = mock_inst

            client = AIClient(prof, api_key="dummy")
            res = client.test_connection()
            self.assertTrue(res["success"])
            self.assertEqual(res["actual_model"], "gemini-3.6-flash")
            self.assertEqual(res["model_match_status"], "mismatch")

            mock_inst.models.generate_content.side_effect = errors.ClientError(
                400, {"error": {"message": "temperature is not supported"}}
            )
            res_err = client.test_connection()
            self.assertFalse(res_err["success"])
            self.assertEqual(res_err["status_code"], 400)
            self.assertIn("temperature非対応", res_err["message"])

    # ------------------------------------------------------------------
    # 4. MainApp: カタログ欠損時確認ダイアログ / 不一致時1回ダイアログ＆紫ヘッダー
    # ------------------------------------------------------------------

    def test_07_main_catalog_corrupt_confirmation_cancels_or_proceeds(self):
        """model_catalog.json 破損時、いいえ選択で送信中止・API未呼び出し・WAV保持になること"""
        cfg = ConfigManager()
        cfg.save_profiles([
            {
                "id": "t_ai", "name": "TEST AI", "environment": "TEST", "provider": "google_ai_studio",
                "model": "gemini-3.5-flash", "region": "", "auth_type": "api_key", "credential_ref": "c_t1",
                "project_id": "", "is_active": True, "api_verification_status": "verified",
            }
        ])

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.withdraw()
        app.vault_status = VaultStatus.HEALTHY
        app.active_key = b"\x01" * 32
        app.active_key_id = b"\x02" * 8
        app.active_key_info = {"hmac_key": app.active_key, "key_id": app.active_key_id}
        app.validator = AudioProvenanceValidator(app.active_key, app.active_key_id)
        app.current_env = "TEST"
        active_prof = Profile(**cfg.load_profiles()[0])

        with patch.object(app, "_get_active_profile_for_env", return_value=active_prof), \
             patch("main.keyring.get_password", return_value="dummy_key"), \
             patch("main.load_model_catalog_with_status", return_value=({}, "corrupt", "broken")), \
             patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask, \
             patch("main.AIClient") as mock_ai_cls:
            app._start_transmission_thread(self.test_wav, send_mode="normal", is_external=False)
            mock_ask.assert_called_once()
            mock_ai_cls.assert_not_called()
            self.assertTrue(os.path.exists(self.test_wav))

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_08_main_mismatch_shows_once_warning_and_purple_header_without_overwriting_model(self):
        """送信成功時に設定モデルと実処理モデルが異なれば、1回目のみ警告ダイアログを表示し、
        設定モデル自体は上書きせず、紫色の「別モデル動作中」ヘッダーへ更新すること"""
        cfg = ConfigManager()
        cfg.save_profiles([
            {
                "id": "t_ai", "name": "TEST AI", "environment": "TEST", "provider": "google_ai_studio",
                "model": "gemini-3.5-flash", "region": "", "auth_type": "api_key", "credential_ref": "c_t1",
                "project_id": "", "is_active": True, "api_verification_status": "verified",
            }
        ])

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.withdraw()
        app.current_env = "TEST"

        success_result = {
            "success": True,
            "text": "## S\n咳\n## O\n正常",
            "finish_reason": "STOP",
            "actual_model": "gemini-3.6-flash",
            "model_match_status": "mismatch",
            "configured_model": "gemini-3.5-flash",
            "profile_id": "t_ai",
            "provider": "google_ai_studio",
            "is_mock": False,
        }

        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch("main.keyring.get_password", return_value="dummy_key"):
            app._on_transmission_finished(
                result=success_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            mock_warn.assert_called_once()
            self.assertIn("実処理モデルの自動切替通知", mock_warn.call_args[0][0])

            # 2回目は同じ不一致に対してポップアップを出さない
            app._on_transmission_finished(
                result=success_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            mock_warn.assert_called_once()

            self.assertEqual(app.lbl_status_text.cget("text"), "別モデル動作中")
            self.assertIn("実処理: gemini-3.6-flash", app.lbl_header_info.cget("text"))

        saved = cfg.load_profiles()
        self.assertEqual(saved[0]["model"], "gemini-3.5-flash")  # 自動上書き禁止
        self.assertEqual(saved[0]["last_actual_model"], "gemini-3.6-flash")
        self.assertEqual(saved[0]["model_match_status"], "mismatch")

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 5. ProfileSettingsDialog: 選択＋手書き両対応と紫ステータス表示
    # ------------------------------------------------------------------

    def test_09_editable_model_combobox_and_purple_mismatch_status_in_dialog(self):
        """EditableModelComboBox が選択と手書きの両方を扱え、不一致時に紫表示になること"""
        root = ctk.CTk()
        root.withdraw()
        try:
            combo = EditableModelComboBox(root, values=get_provider_model_candidates("google_ai_studio"), state="normal")
            combo.delete(0, "end")
            combo.insert(0, "gemini-custom-handtyped")
            self.assertEqual(combo.get(), "gemini-custom-handtyped")
        finally:
            try:
                root.destroy()
            except Exception:
                pass

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        from app_logger import setup_logger
        dialog.logger = setup_logger()
        dialog._is_testing = True
        dialog._active_test_id = "t_mm"
        dialog.btn_conn_test = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._show_connection_result_dialog = MagicMock()
        dialog.profiles = [
            {
                "id": "p1", "name": "TEST AI", "environment": "TEST", "provider": "google_ai_studio",
                "model": "gemini-3.5-flash", "region": "", "auth_type": "api_key",
                "credential_ref": "c1", "api_verification_status": "unverified",
            }
        ]

        res = {
            "success": True,
            "elapsed": 0.45,
            "actual_model": "gemini-3.6-flash",
            "model_match_status": "mismatch",
        }
        dialog._on_test_finished(res, dialog.profiles[0], 0)

        self.assertEqual(dialog.profiles[0]["model"], "gemini-3.5-flash")
        self.assertEqual(dialog.profiles[0]["last_actual_model"], "gemini-3.6-flash")
        self.assertEqual(dialog.profiles[0]["model_match_status"], "mismatch")
        title, msg = dialog._show_connection_result_dialog.call_args[0][:2]
        self.assertIn("別モデルで自動処理", title)
        self.assertIn("実処理モデル：gemini-3.6-flash", msg)

        # リスト色の紫判定確認
        dialog.pending_api_keys = {"c1": "dummy"}
        self.assertEqual(dialog._get_status_color(dialog.profiles[0]), "#8e24aa")

    def test_10_main_resets_mismatch_notice_on_profile_save_and_logs_temperature(self):
        """AI接続設定の保存・切替や一致回復で1回通知キャッシュがリセットされ、監査ログに temperature 有無が出力されること"""
        cfg = ConfigManager()
        cfg.save_profiles([
            {
                "id": "t_ai", "name": "TEST AI", "environment": "TEST", "provider": "google_ai_studio",
                "model": "gemini-3.5-flash", "region": "", "auth_type": "api_key", "credential_ref": "c_t1",
                "project_id": "", "is_active": True, "api_verification_status": "verified",
            }
        ])

        app = MeSAPrototypeApp(records_dir=self.records_dir)
        app.withdraw()
        app.current_env = "TEST"

        mismatch_result = {
            "success": True,
            "text": "## S\n咳\n## O\n正常",
            "finish_reason": "STOP",
            "actual_model": "gemini-3.6-flash",
            "model_match_status": "mismatch",
            "configured_model": "gemini-3.5-flash",
            "temperature_sent": None,
            "temperature_reason": "catalog_unavailable",
            "profile_id": "t_ai",
            "provider": "google_ai_studio",
            "is_mock": False,
        }
        match_result = {
            "success": True,
            "text": "## S\n咳\n## O\n正常",
            "finish_reason": "STOP",
            "actual_model": "gemini-3.5-flash",
            "model_match_status": "match",
            "configured_model": "gemini-3.5-flash",
            "temperature_sent": 0.0,
            "temperature_reason": "listed_send",
            "profile_id": "t_ai",
            "provider": "google_ai_studio",
            "is_mock": False,
        }

        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch("main.keyring.get_password", return_value="dummy_key"), \
             patch.object(app.logger, "info") as mock_log_info:
            app._on_transmission_finished(
                result=mismatch_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            self.assertEqual(mock_warn.call_count, 1)
            logged_msgs = [str(c.args[0]) for c in mock_log_info.call_args_list if c.args]
            self.assertTrue(any("temperature=非指定(カタログ異常)" in m for m in logged_msgs))

            # 設定画面で保存 (_on_profile_activated) すると 1 回通知記憶がリセットされる
            app._on_profile_activated(cfg.load_profiles()[0])
            app._on_transmission_finished(
                result=mismatch_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            self.assertEqual(mock_warn.call_count, 2)

            # 一致応答 (match) が返ると該当プロファイルの通知記憶もリセットされ、監査ログに指定値が残る
            mock_log_info.reset_mock()
            app._on_transmission_finished(
                result=match_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            logged_msgs_2 = [str(c.args[0]) for c in mock_log_info.call_args_list if c.args]
            self.assertTrue(any("temperature=指定(0.0)" in m for m in logged_msgs_2))

            app._on_transmission_finished(
                result=mismatch_result, target_path=self.test_wav, send_mode="keep_audio", is_external=False
            )
            self.assertEqual(mock_warn.call_count, 3)

        try:
            app._finalize_and_destroy()
        except Exception:
            pass

    def test_11_gemini_4_hydrogen_and_verified_models_note_in_dialog(self):
        """gemini-4-hydrogen が候補と temperature 非指定に含まれ、設定画面左ペインに疎通確認メモが表示されること"""
        data, status, _ = load_model_catalog_with_status()
        self.assertEqual(status, "ok")
        self.assertEqual(
            get_provider_model_candidates("google_ai_studio", data),
            ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-4-hydrogen"],
        )
        self.assertEqual(
            get_provider_model_candidates("vertex_ai", data),
            ["gemini-3.5-flash", "gemini-3.8-flash"],
        )
        self.assertEqual(resolve_temperature_for_model("gemini-3.5-flash", data, status), (0.0, "listed_send"))
        self.assertEqual(resolve_temperature_for_model("gemini-4-hydrogen", data, status), (None, "listed_omit"))

        note = get_verified_models_note(data)
        self.assertIn("2026/12/19 疎通確認したモデル", note)
        self.assertIn("4-hydro", note)
        self.assertIn("Vertex AI(東京): 3.5 / 3.8", note)
        self.assertIn("Bedrock(東京/JP): Sonnet 4.6", note)
        self.assertIn("4-hydro", get_verified_models_note({}))
        self.assertIn("Bedrock(東京/JP): Sonnet 4.6", get_verified_models_note({}))

        cfg = ConfigManager()
        cfg.save_profiles([
            {
                "id": "t_ai", "name": "TEST AI", "environment": "TEST", "provider": "google_ai_studio",
                "model": "gemini-3.5-flash", "region": "", "auth_type": "api_key", "credential_ref": "c_t1",
                "project_id": "", "is_active": True, "api_verification_status": "verified",
            }
        ])
        root = ctk.CTk()
        root.withdraw()
        try:
            dlg = ProfileSettingsDialog(root, cfg, on_profile_activated=lambda _p: None)
            dlg.withdraw()
            self.assertTrue(hasattr(dlg, "lbl_verified_models_note"))
            displayed = dlg.lbl_verified_models_note.cget("text")
            self.assertIn("4-hydro", displayed)
            self.assertIn("Vertex AI(東京): 3.5 / 3.8", displayed)
            dlg.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
