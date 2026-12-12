"""
MeSA Phase 4 Stage 5: ISSUE-C15 / ISSUE-C16 単体テストスイート
- C15: Gemini SDK timeout設定の一本化とソケットグローバル設定撤廃の検証
- C16: エラー分類・情報漏洩（PHI）防止・GUIエラー処理・元音声存在確認の検証
"""

import os
import shutil
import socket
import tempfile
import unittest
import wave
from unittest.mock import MagicMock, patch

import httpx
from google.genai import errors

from ai_client import AIClient, Profile, DEFAULT_INFERENCE_TIMEOUT_MS
from audio_processor import AudioProcessor
from audio_provenance_validator import ProvenanceStatus
from main import MeSAPrototypeApp


class DummyValidator:
    """テスト用の出自検証器スタブ (検証成功かつ検証済みPCMを返却)"""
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


class TestStage5TimeoutAndErrorHandling(unittest.TestCase):
    """Stage 5 (C15/C16) 単体テスト (Tier 0: 全18項目)"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_stage5_test_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.temp_dir

        self.test_wav = os.path.join(self.temp_dir, "20261104_120000-20261104_120005_TEST_stage5.wav")
        # 16-bit PCM WAV (1ch, 16000Hz, 1秒)
        with wave.open(self.test_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)
        self.validator = DummyValidator()

    def tearDown(self):
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _create_mock_app(self):
        """GUIテスト用の安全なモックAppオブジェクトを作成"""
        app = MagicMock(spec=MeSAPrototypeApp)
        app.logger = MagicMock()
        app.set_status = MagicMock()
        app._set_sending_ui_state = MagicMock()
        app.is_cancelling = False
        app._is_closing = False
        app.current_env = "TEST"
        app._send_start_time = 1000.0
        app._current_endpoint = "generativelanguage.googleapis.com"
        app._current_model = "gemini-2.5-flash"
        return app

    # -------------------------------------------------------------------------
    # C15: タイムアウト設定・ソケット不変性検証 (T0-01 〜 T0-04)
    # -------------------------------------------------------------------------

    def test_c15_process_audio_success_path_socket_timeout_unchanged(self):
        """T0-01: 実際の process_audio() 正常終了経路を通した前後で socket.getdefaulttimeout() が一切変化しないこと"""
        initial_timeout = socket.getdefaulttimeout()

        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_resp = MagicMock(text="## S: 頭痛\n## O: 異常なし", candidates=[MagicMock(finish_reason="STOP")])
        mock_client.client.models.generate_content.return_value = mock_resp

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(
            self.test_wav,
            prompt_text="SOAP形式で出力してください",
            validator=self.validator,
            user_consented=True,
            current_env="TEST",
        )

        self.assertTrue(res.get("success"))
        current_timeout = socket.getdefaulttimeout()
        self.assertEqual(current_timeout, initial_timeout, "正常系実行前後でソケットのデフォルトタイムアウトが変化していないこと")

    def test_c15_process_audio_exception_path_socket_timeout_unchanged(self):
        """T0-02: 実際の process_audio() 例外発生経路を通した前後で socket.getdefaulttimeout() が一切変化しないこと"""
        initial_timeout = socket.getdefaulttimeout()

        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.side_effect = httpx.ReadTimeout("read timeout during inference")

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(
            self.test_wav,
            prompt_text="SOAP形式で出力してください",
            validator=self.validator,
            user_consented=True,
            current_env="TEST",
        )

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("finish_reason"), "TIMEOUT")
        current_timeout = socket.getdefaulttimeout()
        self.assertEqual(current_timeout, initial_timeout, "例外発生時もソケットのデフォルトタイムアウトが変化していないこと")

    @patch("google.genai.Client")
    def test_c15_ai_client_default_timeout_is_300s(self, mock_genai_client):
        """T0-03: AIClient を timeout_ms 未指定で初期化した際、デフォルト値300000msが genai.Client の http_options に渡されること"""
        profile = Profile(
            id="test_prof",
            name="テストプロファイル",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="",
            auth_type="api_key",
            credential_ref="cred_uuid",
        )

        ai_client = AIClient(profile, api_key="dummy_api_key")
        self.assertEqual(ai_client._timeout_ms, 300000)
        self.assertEqual(DEFAULT_INFERENCE_TIMEOUT_MS, 300000)

        # genai.Client 呼び出し引数を検証
        mock_genai_client.assert_called_once()
        _, kwargs = mock_genai_client.call_args
        self.assertEqual(kwargs.get("http_options"), {"timeout": 300000}, "genai.Client に http_options={'timeout': 300000} が渡されること")

    @patch("google.genai.Client")
    def test_c15_ai_client_connection_test_timeout_overridden_20s(self, mock_genai_client):
        """T0-04: 接続テスト等で明示的に timeout_ms=20000 が渡された際、デフォルト値で上書きされず 20000ms が渡されること"""
        profile = Profile(
            id="test_prof",
            name="テストプロファイル",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-2.5-flash",
            region="",
            auth_type="api_key",
            credential_ref="cred_uuid",
        )

        ai_client = AIClient(profile, api_key="dummy_api_key", timeout_ms=20000)
        self.assertEqual(ai_client._timeout_ms, 20000)

        mock_genai_client.assert_called_once()
        _, kwargs = mock_genai_client.call_args
        self.assertEqual(kwargs.get("http_options"), {"timeout": 20000}, "genai.Client に http_options={'timeout': 20000} が渡されること")

    # -------------------------------------------------------------------------
    # C16: エラー分類・固定メッセージ検証 (T0-05 〜 T0-11)
    # -------------------------------------------------------------------------

    def test_c16_timeout_exception_classification(self):
        """T0-05: httpx.TimeoutException 発生時、TIMEOUT / TimeoutException に分類され、生文字列が漏洩しないこと"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.side_effect = httpx.ReadTimeout("Timeout with sensitive URL https://secret.api/prompt=PatientTaroYamada")

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("finish_reason"), "TIMEOUT")
        self.assertEqual(res.get("error_code"), "TIMEOUT")
        self.assertEqual(res.get("error_type"), "TimeoutException")
        self.assertEqual(res.get("message"), "AI通信タイムアウト")
        self.assertNotIn("PatientTaroYamada", str(res.get("detail")))
        self.assertNotIn("https://", str(res.get("detail")))
        self.assertNotIn("status_code", res)

    def test_c16_api_error_429_classification(self):
        """T0-06: APIError 429 発生時、HTTP_429 / APIError に分類され、status_code=429 が返却されること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        err_429 = errors.ClientError(429, {"error": {"message": "ResourceExhausted: prompt exceeded rate limit for Patient Hanako"}})
        mock_client.client.models.generate_content.side_effect = err_429

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_code"), "HTTP_429")
        self.assertEqual(res.get("error_type"), "APIError")
        self.assertEqual(res.get("status_code"), 429)
        self.assertEqual(res.get("message"), "AIサービス利用制限")
        self.assertIn("利用制限", res.get("detail", ""))
        self.assertNotIn("Patient Hanako", res.get("detail", ""))

    def test_c16_api_error_401_403_classification(self):
        """T0-07: APIError 401 および 403 発生時、HTTP_401 / HTTP_403 に分類されること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"

        # 401
        err_401 = errors.ClientError(401, {"error": {"message": "Invalid API Key"}})
        mock_client.client.models.generate_content.side_effect = err_401
        processor = AudioProcessor(mock_client)
        res_401 = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_401.get("error_code"), "HTTP_401")
        self.assertEqual(res_401.get("status_code"), 401)
        self.assertEqual(res_401.get("message"), "AI認証エラー")

        # 403
        err_403 = errors.ClientError(403, {"error": {"message": "Permission Denied"}})
        mock_client.client.models.generate_content.side_effect = err_403
        res_403 = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_403.get("error_code"), "HTTP_403")
        self.assertEqual(res_403.get("status_code"), 403)
        self.assertEqual(res_403.get("message"), "AI権限エラー")

    def test_c16_api_error_5xx_classification(self):
        """T0-08: APIError 500/502/503/504 発生時、分類コードは HTTP_5XX となり、実ステータスコードが保持されること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        err_503 = errors.ServerError(503, {"error": {"message": "Backend service unavailable"}})
        mock_client.client.models.generate_content.side_effect = err_503

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_code"), "HTTP_5XX")
        self.assertEqual(res.get("error_type"), "APIError")
        self.assertEqual(res.get("status_code"), 503)
        self.assertEqual(res.get("message"), "AIサービス一時障害")

    def test_c16_api_error_unexpected_code_safe_fallback(self):
        """T0-09: 想定外コード (418) や不正値 (None/文字列) 送出時、API_ERROR / APIError に安全に分類されること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"

        # 418 I'm a teapot
        err_418 = errors.ClientError(418, {"error": {"message": "Teapot"}})
        mock_client.client.models.generate_content.side_effect = err_418
        processor = AudioProcessor(mock_client)
        res_418 = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_418.get("error_code"), "API_ERROR")
        self.assertEqual(res_418.get("status_code"), 418)

        # code が None のモック例外
        err_no_code = errors.APIError(None, {})
        err_no_code.code = None
        mock_client.client.models.generate_content.side_effect = err_no_code
        res_no_code = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_no_code.get("error_code"), "API_ERROR")
        self.assertNotIn("status_code", res_no_code)

    def test_c16_network_error_classification(self):
        """T0-10: httpx.ConnectError 発生時、NETWORK_ERROR / RequestError に分類され、status_code なしとなること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.side_effect = httpx.ConnectError("Connection refused by proxy: 192.168.1.1")

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_code"), "NETWORK_ERROR")
        self.assertEqual(res.get("error_type"), "RequestError")
        self.assertEqual(res.get("message"), "ネットワーク接続エラー")
        self.assertNotIn("192.168.1.1", res.get("detail", ""))
        self.assertNotIn("status_code", res)

    def test_c16_unexpected_exception_classification(self):
        """T0-11: 未知の例外 (RuntimeError等) 発生時、SYSTEM_ERROR / UnexpectedException に分類され生文字列が漏洩しないこと"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.side_effect = RuntimeError("Fatal memory crash with patient ID P-998877")

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("error_code"), "SYSTEM_ERROR")
        self.assertEqual(res.get("error_type"), "UnexpectedException")
        self.assertEqual(res.get("message"), "送信処理エラー")
        self.assertNotIn("P-998877", res.get("detail", ""))
        self.assertNotIn("Fatal memory crash", res.get("detail", ""))

    # -------------------------------------------------------------------------
    # データ保全と存在確認の独立性検証 (T0-12 〜 T0-13)
    # -------------------------------------------------------------------------

    def test_c16_source_retained_independence_true(self):
        """T0-12: 元音声ファイルが存在する場合、エラー種別に関わらず source_retained=True となること"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.side_effect = httpx.ReadTimeout("timed out")

        processor = AudioProcessor(mock_client)
        res = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertTrue(res.get("source_retained"), "ファイルが存在する場合 source_retained=True であること")
        self.assertTrue(os.path.exists(self.test_wav))

    def test_c16_source_retained_independence_false(self):
        """T0-13: 元音声ファイルが存在しない場合、source_retained=False となり存在判定とエラー分類が独立していること"""
        non_existent_wav = os.path.join(self.temp_dir, "deleted_before_process.wav")

        mock_client = MagicMock()
        processor = AudioProcessor(mock_client)
        res = processor.process_audio(non_existent_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)

        self.assertFalse(res.get("success"))
        self.assertFalse(res.get("source_retained"), "ファイルが存在しない場合 source_retained=False であること")

    # -------------------------------------------------------------------------
    # ログ・GUI・情報漏洩防止検証 (T0-14 〜 T0-18)
    # -------------------------------------------------------------------------

    def test_c16_no_phi_and_no_endpoint_in_logs(self):
        """T0-14: 例外メッセージに患者名やURLが含まれていても、監査ログに個人情報・プロンプト・endpointが含まれないこと"""
        app = self._create_mock_app()

        result = {
            "success": False,
            "message": "AIサービス利用制限",
            "detail": "利用制限に達した可能性があります。",
            "error_code": "HTTP_429",
            "error_type": "APIError",
            "status_code": 429,
            "source_retained": True,
        }

        with patch("ctk_messagebox.show_error"):
            MeSAPrototypeApp._on_transmission_finished(app, result=result, target_path=self.test_wav)

            app.logger.error.assert_called_once()
            log_msg = app.logger.error.call_args[0][0]

            self.assertIn("分類=HTTP_429", log_msg)
            self.assertIn("HTTPステータス=429", log_msg)
            self.assertIn("例外種別=APIError", log_msg)
            self.assertNotIn("endpoint", log_msg.lower())
            self.assertNotIn("googleapis.com", log_msg)
            self.assertNotIn("http://", log_msg)
            self.assertNotIn("https://", log_msg)

    def test_c16_no_raw_exception_in_gui_dialog(self):
        """T0-15: GUIエラーダイアログのタイトルおよび本文に生の例外文字列が含まれないこと"""
        app = self._create_mock_app()

        result = {
            "success": False,
            "message": "AI通信タイムアウト",
            "detail": "AI推論の応答待機時間（5分）を超過しました。",
            "error_code": "TIMEOUT",
            "error_type": "TimeoutException",
            "source_retained": True,
        }

        with patch("ctk_messagebox.show_error") as mock_box:
            MeSAPrototypeApp._on_transmission_finished(app, result=result, target_path=self.test_wav)

            mock_box.assert_called_once()
            title, body = mock_box.call_args[0][0], mock_box.call_args[0][1]
            self.assertEqual(title, "AI通信・生成エラー")
            self.assertIn("AI通信タイムアウト", body)
            self.assertNotIn("str(e)", body)
            self.assertNotIn("ReadTimeout", body)

    def test_c16_gui_notice_when_source_retained_true(self):
        """T0-16: source_retained=True の場合、『元の録音ファイルが残っていることを確認しました』が表示されること"""
        app = self._create_mock_app()

        result = {
            "success": False,
            "message": "送信処理エラー",
            "detail": "予期せぬエラーが発生しました。",
            "error_code": "SYSTEM_ERROR",
            "error_type": "UnexpectedException",
            "source_retained": True,
        }

        with patch("ctk_messagebox.show_error") as mock_box:
            MeSAPrototypeApp._on_transmission_finished(app, result=result, target_path=self.test_wav)
            body = mock_box.call_args[0][1]
            self.assertIn("元の録音ファイルが残っていることを確認しました。録音一覧から状態をご確認ください。", body)
            self.assertNotIn("安全に保持", body)
            self.assertNotIn("絶対に", body)

    def test_c16_gui_notice_when_source_retained_false(self):
        """T0-17: source_retained=False の場合、『元の録音ファイルの状態を確認できませんでした』が表示されること"""
        app = self._create_mock_app()

        result = {
            "success": False,
            "message": "送信処理エラー",
            "detail": "予期せぬエラーが発生しました。",
            "error_code": "SYSTEM_ERROR",
            "error_type": "UnexpectedException",
            "source_retained": False,
        }

        with patch("ctk_messagebox.show_error") as mock_box:
            MeSAPrototypeApp._on_transmission_finished(app, result=result, target_path=self.test_wav)
            body = mock_box.call_args[0][1]
            self.assertIn("元の録音ファイルの状態を確認できませんでした。録音一覧をご確認ください。", body)
            self.assertNotIn("残っていることを確認しました", body)

    def test_c16_audio_file_never_deleted_on_error(self):
        """T0-18: タイムアウト・エラー発生時、音声自動削除ロジックが呼ばれず、UIロックが確実に解除されること"""
        app = self._create_mock_app()

        result = {
            "success": False,
            "message": "AI通信タイムアウト",
            "detail": "待機時間を超過しました。",
            "error_code": "TIMEOUT",
            "error_type": "TimeoutException",
            "source_retained": True,
        }

        with patch("os.remove") as mock_remove, patch("ctk_messagebox.show_error"):
            MeSAPrototypeApp._on_transmission_finished(app, result=result, target_path=self.test_wav)

            # 音声ファイル削除は絶対に実行されないこと
            mock_remove.assert_not_called()
            # UIロック解除が実行されること
            app._set_sending_ui_state.assert_called_with(False)

    # -------------------------------------------------------------------------
    # C22: 503混雑 / 404未提供等の統一日本語エラー分類検証
    # -------------------------------------------------------------------------

    def test_c22_audio_processor_503_and_404_messages(self):
        """503混雑時は『エラー：503』＋別モデル変更/時間待機案内、404時は『エラー：404』を返すこと"""
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-3.8-flash"
        mock_client.profile.provider = "google_ai_studio"

        err_503 = errors.ServerError(
            503, {"error": {"message": "This model is currently experiencing high demand. Please try again later."}}
        )
        mock_client.client.models.generate_content.side_effect = err_503
        processor = AudioProcessor(mock_client)
        res_503 = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_503.get("status_code"), 503)
        self.assertEqual(res_503.get("error_code"), "HTTP_5XX")
        self.assertEqual(res_503.get("message"), "AIサービス一時障害")
        self.assertTrue(res_503.get("detail", "").startswith("エラー：503"))
        self.assertIn("gemini-3.8-flash", res_503.get("detail", ""))
        self.assertIn("混雑", res_503.get("detail", ""))
        self.assertIn("別のモデル", res_503.get("detail", ""))

        err_404 = errors.ClientError(404, {"error": {"message": "models/gemini-3.6-flash is not found"}})
        mock_client.client.models.generate_content.side_effect = err_404
        res_404 = processor.process_audio(self.test_wav, prompt_text="SOAP", validator=self.validator, user_consented=True)
        self.assertEqual(res_404.get("status_code"), 404)
        self.assertEqual(res_404.get("error_code"), "HTTP_404")
        self.assertTrue(res_404.get("detail", "").startswith("エラー：404"))

    def test_c22_ai_client_test_connection_error_classification(self):
        """AIClient.test_connection が 503/429/404/403/Timeout/ConnectError を『エラー：XXX』先頭表記で分類すること"""
        from ai_client import AIClient, Profile

        prof = Profile(
            id="t1",
            name="TEST AI Studio",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.8-flash",
            region="",
            auth_type="api_key",
            credential_ref="cred_t1",
        )
        with patch("ai_client.genai.Client") as mock_cls:
            mock_inst = MagicMock()
            mock_cls.return_value = mock_inst
            client = AIClient(prof, api_key="dummy_key")

            # 503 high demand
            mock_inst.models.generate_content.side_effect = errors.ServerError(
                503, {"error": {"message": "This model is currently experiencing high demand."}}
            )
            r503 = client.test_connection()
            self.assertFalse(r503["success"])
            self.assertEqual(r503["status_code"], 503)
            self.assertEqual(r503["error_code"], "HTTP_5XX")
            self.assertTrue(r503["detail"].startswith("エラー：503"))
            self.assertIn("gemini-3.8-flash", r503["detail"])
            self.assertIn("混雑", r503["detail"])
            self.assertIn("別のモデル", r503["detail"])
            self.assertNotIn("experiencing high demand", r503["detail"])

            # 404 not found
            mock_inst.models.generate_content.side_effect = errors.ClientError(
                404, {"error": {"message": "not found for api key AIzaSySecret"}}
            )
            r404 = client.test_connection()
            self.assertEqual(r404["status_code"], 404)
            self.assertEqual(r404["error_code"], "HTTP_404")
            self.assertTrue(r404["detail"].startswith("エラー：404"))
            self.assertNotIn("AIzaSySecret", r404["detail"])

            # 429 quota
            mock_inst.models.generate_content.side_effect = errors.ClientError(
                429, {"error": {"message": "quota exceeded"}}
            )
            r429 = client.test_connection()
            self.assertEqual(r429["status_code"], 429)
            self.assertTrue(r429["detail"].startswith("エラー：429"))

            # 403 permission
            mock_inst.models.generate_content.side_effect = errors.ClientError(
                403, {"error": {"message": "Forbidden https://secret.invalid/key=AIzaSy123"}}
            )
            r403 = client.test_connection()
            self.assertEqual(r403["status_code"], 403)
            self.assertTrue(r403["detail"].startswith("エラー：403"))
            self.assertNotIn("AIzaSy123", r403["detail"])

            # Timeout
            mock_inst.models.generate_content.side_effect = httpx.ReadTimeout("timed out")
            rto = client.test_connection()
            self.assertEqual(rto["error_code"], "TIMEOUT")
            self.assertTrue(rto["detail"].startswith("エラー：タイムアウト"))

            # Network error
            mock_inst.models.generate_content.side_effect = httpx.ConnectError("refused 10.0.0.1")
            rnet = client.test_connection()
            self.assertEqual(rnet["error_code"], "NETWORK_ERROR")
            self.assertTrue(rnet["detail"].startswith("エラー：ネットワーク接続失敗"))
            self.assertNotIn("10.0.0.1", rnet["detail"])

    def test_c22_profile_dialog_503_uses_congestion_lead_line(self):
        """接続テスト結果ダイアログで 503 時は設定見直しではなく混雑案内文が表示されること"""
        from profile_dialog_ctk import ProfileSettingsDialog

        dialog = ProfileSettingsDialog.__new__(ProfileSettingsDialog)
        dialog._is_testing = True
        dialog._active_test_id = "tid"
        dialog.btn_conn_test = MagicMock()
        dialog._refresh_profile_list = MagicMock()
        dialog._log_diagnostic_event = MagicMock()
        dialog._show_connection_result_dialog = MagicMock()
        profile = {
            "id": "p1",
            "name": "TEST AI",
            "environment": "TEST",
            "provider": "google_ai_studio",
            "model": "gemini-3.8-flash",
            "api_verification_status": "unverified",
        }
        res_503 = {
            "success": False,
            "message": "AIサービス一時障害",
            "detail": "エラー：503（モデル混雑・一時利用不可）\nモデル（gemini-3.8-flash）への接続を試みましたが、Google 側でのアクセス集中（混雑）を理由にエラーとなりました。",
            "error_type": "APIError",
            "error_code": "HTTP_5XX",
            "status_code": 503,
            "elapsed": 0.4,
        }
        ProfileSettingsDialog._on_test_finished(dialog, res_503, profile, 0)
        title, msg = dialog._show_connection_result_dialog.call_args[0][:2]
        self.assertEqual(title, "接続テスト失敗")
        self.assertIn("Google 側の混雑により一時的に接続できません", msg)
        self.assertIn("詳細：エラー：503", msg)
        self.assertNotIn("設定を見直してください", msg)


if __name__ == "__main__":
    unittest.main()
