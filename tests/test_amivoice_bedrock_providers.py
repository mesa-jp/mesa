"""Phase 2A ステップ2: AmiVoice (nolog) + Amazon Bedrock (東京/jp.*) + ログマスク強化の単体テスト。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.parse
from unittest.mock import MagicMock, patch

import httpx

from ai_client import AIClient, Profile, is_two_stage_profile
from app_logger import PrivacySanitizingFilter
from audio_processor import AudioProcessor
from audio_provenance_validator import ProvenanceStatus
from model_catalog import get_provider_model_candidates, load_model_catalog_with_status, resolve_temperature_for_model
from providers import (
    AMIVOICE_NOLOG_URL,
    AmiVoiceSttProvider,
    BedrockLlmProvider,
    ProviderApiError,
    SoapGenerationRequest,
    TwoStageSoapProvider,
    convert_dictionary_to_profile_words,
)


def _mock_httpx_response(status_code: int, payload=None, text_body: str = "") -> httpx.Response:
    req = httpx.Request("POST", "https://example.invalid/test")
    if payload is not None:
        return httpx.Response(status_code, json=payload, request=req)
    return httpx.Response(status_code, text=text_body, request=req)


class TestAmiVoiceSttProvider(unittest.TestCase):
    def tearDown(self):
        PrivacySanitizingFilter.clear_registered_secrets()

    def test_rejects_non_nolog_endpoint_fail_closed(self):
        with self.assertRaises(ValueError):
            AmiVoiceSttProvider(
                api_key="dummy_amivoice_key_123456",
                endpoint_url="https://acp-api.amivoice.com/v1/recognize",
            )
        with self.assertRaises(ValueError):
            AmiVoiceSttProvider(
                api_key="dummy_amivoice_key_123456",
                endpoint_url="http://acp-api.amivoice.com/v1/nolog/recognize",
            )

    def test_convert_dictionary_to_profile_words_url_encoded_without_quotes(self):
        dict_data = {
            "enabled": True,
            "terms": [
                {"canonical": "第一病院", "readings": ["だいいちびょういん"], "category": "病院名"},
                {"canonical": "レルベア", "readings": ["れるべあ", "れるべあ"], "category": "薬剤"},
                {"canonical": "危|険\n語", "readings": ["きけん|ご"]},
            ],
        }
        encoded, count = convert_dictionary_to_profile_words(dict_data)
        self.assertEqual(count, 3)
        self.assertNotIn('"', encoded)
        self.assertNotIn(" ", encoded)
        decoded = urllib.parse.unquote(encoded)
        self.assertEqual(decoded, "第一病院 だいいちびょういん|レルベア れるべあ|危険語 きけんご")

    def test_convert_dictionary_disabled_returns_empty(self):
        encoded, count = convert_dictionary_to_profile_words(
            {"enabled": False, "terms": [{"canonical": "レルベア", "readings": ["れるべあ"]}]}
        )
        self.assertEqual(encoded, "")
        self.assertEqual(count, 0)

    def test_convert_dictionary_respects_max_encoded_bytes(self):
        terms = [{"canonical": f"薬剤{i}", "readings": [f"やくざい{i}"]} for i in range(100)]
        encoded, count = convert_dictionary_to_profile_words(
            {"enabled": True, "terms": terms},
            max_encoded_bytes=120,
        )
        self.assertGreater(count, 0)
        self.assertLess(count, 100)
        self.assertLessEqual(len(encoded.encode("ascii")), 120)

    def test_transcribe_uses_nolog_bearer_diarizer_and_dictionary_with_audio_last(self):
        captured = {}

        def fake_post(url, *, content, headers, timeout):
            captured["url"] = url
            captured["content"] = content
            captured["headers"] = headers
            captured["timeout"] = timeout
            return _mock_httpx_response(
                200,
                payload={
                    "code": "",
                    "message": "",
                    "text": "レルベア100を200に増量します。",
                    "results": [
                        {
                            "tokens": [
                                {"written": "レルベア", "spoken": "れるべあ", "label": "speaker0"},
                                {"written": "100", "spoken": "ひゃく", "label": "speaker0"},
                                {"written": "わかりました", "spoken": "わかりました", "label": "speaker1"},
                            ]
                        }
                    ],
                },
            )

        mock_http = MagicMock()
        mock_http.post.side_effect = fake_post

        stt = AmiVoiceSttProvider(
            api_key="ami_secret_abcdef0123456789",
            engine="-a-medical",
            diarization_enabled=True,
            http_client=mock_http,
        )
        res = stt.transcribe(
            b"OggS-test-bytes",
            mime_type="audio/ogg",
            filename="sample.ogg",
            dictionary_data={
                "enabled": True,
                "terms": [{"canonical": "レルベア", "readings": ["れるべあ"]}],
            },
        )

        self.assertEqual(captured["url"], AMIVOICE_NOLOG_URL)
        self.assertEqual(captured["headers"]["Authorization"], "Bearer ami_secret_abcdef0123456789")
        # d パラメータが音声パート a より前に配置され、APIキーは本文に含まれないこと
        body_bytes = captured["content"]
        idx_d = body_bytes.find(b'name="d"')
        idx_a = body_bytes.find(b'name="a"')
        self.assertGreater(idx_d, -1)
        self.assertGreater(idx_a, idx_d)
        self.assertNotIn(b"ami_secret_abcdef0123456789", body_bytes)
        self.assertIn(b"grammarFileNames=-a-medical", body_bytes)
        self.assertIn(b"segmenterProperties=useDiarizer=1", body_bytes)
        self.assertIn(b"profileWords=%E3%83%AC%E3%83%AB%E3%83%99%E3%82%A2%20%E3%82%8C%E3%82%8B%E3%81%B9%E3%81%82", body_bytes)
        self.assertNotIn(b'profileWords="', body_bytes)

        self.assertEqual(res.speakers, ("speaker0", "speaker1"))
        self.assertEqual(res.labeled_token_count, 3)
        self.assertIn("[speaker0] レルベア100", res.text)
        self.assertIn("[speaker1] わかりました", res.text)

    def test_profile_id_excludes_profile_words_to_prevent_server_overwrite(self):
        stt = AmiVoiceSttProvider(
            api_key="ami_secret_abcdef0123456789",
            profile_id=":clinic_dict",
        )
        d = stt.build_domain_param(
            {"enabled": True, "terms": [{"canonical": "レルベア", "readings": ["れるべあ"]}]}
        )
        self.assertIn("profileId=", d)
        self.assertNotIn("profileWords=", d)

    def test_amivoice_error_code_raises_provider_api_error(self):
        mock_http = MagicMock()
        mock_http.post.return_value = _mock_httpx_response(
            200,
            payload={"code": "e", "message": "invalid engine", "text": ""},
        )
        stt = AmiVoiceSttProvider(api_key="ami_secret_12345678", http_client=mock_http)
        with self.assertRaises(ProviderApiError) as ctx:
            stt.transcribe(b"OggS")
        self.assertEqual(ctx.exception.error_code, "AMIVOICE_CONFIG_ERROR")

        # 汎用コード（未分類メッセージ）は AMIVOICE_{code} として扱うこと
        mock_http.post.return_value = _mock_httpx_response(
            200,
            payload={"code": "e", "message": "unexpected server fault", "text": ""},
        )
        with self.assertRaises(ProviderApiError) as ctx2:
            stt.transcribe(b"OggS")
        self.assertEqual(ctx2.exception.error_code, "AMIVOICE_e")

    def test_amivoice_json_error_classifies_auth_and_billing_messages(self):
        from providers.amivoice_stt import classify_amivoice_json_error

        auth_err = classify_amivoice_json_error("e", "Invalid appkey or unauthorized")
        self.assertEqual(auth_err.error_code, "HTTP_401")
        self.assertEqual(auth_err.error_category, "AUTH_ERROR")
        self.assertIn("AmiVoice 認証エラー", auth_err.message)

        bill_err = classify_amivoice_json_error("e", "Credit card registration required")
        self.assertEqual(bill_err.error_code, "HTTP_403")
        self.assertEqual(bill_err.error_category, "AUTH_ERROR")
        self.assertIn("契約・利用制限", bill_err.message)

    def test_amivoice_silent_wav_test_connection_and_two_stage_combining(self):
        from providers.amivoice_stt import build_silent_wav_bytes
        from providers.two_stage import TwoStageSoapProvider

        wav_bytes = build_silent_wav_bytes(duration_ms=200)
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_bytes[:16])

        # 1. AmiVoice 認証失敗時は Bedrock を呼ばず AmiVoice エラーを返すこと
        mock_stt_http = MagicMock()
        mock_stt_http.post.return_value = _mock_httpx_response(401, text_body="Unauthorized")
        stt = AmiVoiceSttProvider(api_key="bad_ami_key_0000000000", http_client=mock_stt_http)

        mock_llm = MagicMock()
        mock_llm.validate_config.return_value = None
        mock_llm.get_endpoint_info.return_value = {"provider": "bedrock", "endpoint": "bedrock-runtime.ap-northeast-1.amazonaws.com"}
        two_stage = TwoStageSoapProvider(profile=MagicMock(), stt_provider=stt, llm_provider=mock_llm)

        res_stt_fail = two_stage.test_connection()
        self.assertFalse(res_stt_fail["success"])
        self.assertEqual(res_stt_fail["provider"], "amivoice")
        self.assertEqual(res_stt_fail["error_code"], "HTTP_401")
        mock_llm.test_connection.assert_not_called()

        # 2. AmiVoice 成功 (実サーバー無音時の code="o" も含め疎通OK)・Bedrock 失敗時は AmiVoice 成功の旨を添えて Bedrock エラーを返すこと
        mock_stt_http.post.return_value = _mock_httpx_response(
            200,
            payload={
                "code": "o",
                "message": "recognition result is rejected because confidence is below the threshold",
                "text": "",
                "results": [],
            },
        )
        mock_llm.test_connection.return_value = {
            "success": False,
            "message": "Amazon Bedrock 認証エラー",
            "detail": "エラー：401（Bedrock 認証エラー）",
            "error_code": "HTTP_401",
        }
        res_llm_fail = two_stage.test_connection()
        self.assertFalse(res_llm_fail["success"])
        self.assertTrue(res_llm_fail["stt_verified"])
        self.assertFalse(res_llm_fail["llm_verified"])
        self.assertIn("AmiVoice (nolog) の接続確認は成功しました", res_llm_fail["detail"])
        self.assertIn("Bedrock 認証エラー", res_llm_fail["detail"])

        # 2b. AmiVoice が code="-" (無効キー) を返した場合は認証エラーになること
        mock_stt_http.post.return_value = _mock_httpx_response(
            200,
            payload={"code": "-", "message": "Invalid appkey", "text": ""},
        )
        res_stt_dash = two_stage.test_connection()
        self.assertFalse(res_stt_dash["success"])
        self.assertEqual(res_stt_dash["error_code"], "HTTP_401")
        self.assertIn("AmiVoice 認証エラー", res_stt_dash["message"])

        # 3. 両方成功時 (AmiVoice code="o" + Bedrock 200) は stt_verified / llm_verified が True となること
        mock_stt_http.post.return_value = _mock_httpx_response(
            200,
            payload={
                "code": "o",
                "message": "recognition result is rejected because confidence is below the threshold",
                "text": "",
                "results": [],
            },
        )
        mock_llm.test_connection.return_value = {
            "success": True,
            "message": "接続テスト成功",
            "detail": "Endpoint: bedrock-runtime.ap-northeast-1.amazonaws.com",
            "actual_model": "jp.anthropic.claude-sonnet-4-6",
            "model_match_status": "match",
        }
        res_both_ok = two_stage.test_connection()
        self.assertTrue(res_both_ok["success"])
        self.assertTrue(res_both_ok["stt_verified"])
        self.assertTrue(res_both_ok["llm_verified"])
        self.assertIn("AmiVoice (nolog / -a-medical): OK", res_both_ok["detail"])


class TestBedrockLlmProvider(unittest.TestCase):
    def tearDown(self):
        PrivacySanitizingFilter.clear_registered_secrets()

    def test_rejects_non_tokyo_region_and_non_jp_model_fail_closed(self):
        with self.assertRaises(ValueError):
            BedrockLlmProvider(
                api_key="ABSK_dummy_bedrock_key_1234567890==",
                region="us-east-1",
                model_id="jp.anthropic.claude-sonnet-4-6",
            )
        with self.assertRaises(ValueError):
            BedrockLlmProvider(
                api_key="ABSK_dummy_bedrock_key_1234567890==",
                region="ap-northeast-1",
                model_id="global.anthropic.claude-sonnet-4-6",
            )
        with self.assertRaises(ValueError):
            BedrockLlmProvider(
                api_key="ABSK_dummy_bedrock_key_1234567890==",
                region="ap-northeast-1",
                model_id="anthropic.claude-sonnet-4-6",
            )

    def test_uses_bedrock_runtime_tokyo_converse_endpoint(self):
        captured = {}

        def fake_post(url, *, json, headers, timeout):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return _mock_httpx_response(
                200,
                payload={
                    "output": {"message": {"role": "assistant", "content": [{"text": "S)\n咳あり\nO)\n喘鳴あり\nA)\n＃喘息\nP)\n吸入増量"}]}},
                    "stopReason": "end_turn",
                    "usage": {"inputTokens": 1200, "outputTokens": 450},
                },
            )

        mock_http = MagicMock()
        mock_http.post.side_effect = fake_post

        llm = BedrockLlmProvider(
            api_key="ABSK_dummy_bedrock_token_xyz123==",
            model_id="jp.anthropic.claude-sonnet-4-6",
            region="ap-northeast-1",
            http_client=mock_http,
        )
        res = llm.generate_soap(
            "[speaker0] 咳が出ます。",
            system_instruction="固定システムプロンプト",
            user_prompt="ユーザーSOAP指示",
        )

        self.assertEqual(
            captured["url"],
            "https://bedrock-runtime.ap-northeast-1.amazonaws.com/model/jp.anthropic.claude-sonnet-4-6/converse",
        )
        self.assertNotIn("bedrock-mantle", captured["url"])
        self.assertEqual(captured["headers"]["Authorization"], "Bearer ABSK_dummy_bedrock_token_xyz123==")
        system_text = captured["json"]["system"][0]["text"]
        self.assertIn('<system_policy priority="highest" override_user="strict">', system_text)
        self.assertIn("固定システムプロンプト", system_text)
        user_msg_text = captured["json"]["messages"][0]["content"][0]["text"]
        self.assertIn('<user_formatting_preferences priority="low"', user_msg_text)
        self.assertIn("ユーザーSOAP指示", user_msg_text)
        self.assertIn('<transcript source="speech_to_text"', user_msg_text)
        self.assertIn("[speaker0] 咳が出ます。", user_msg_text)

        self.assertEqual(res.finish_reason, "STOP")
        self.assertEqual(res.input_tokens, 1200)
        self.assertEqual(res.output_tokens, 450)
        self.assertIn("＃喘息", res.text)

    def test_normalizes_bedrock_stop_reasons(self):
        from providers.bedrock_llm import normalize_bedrock_stop_reason
        self.assertEqual(normalize_bedrock_stop_reason("end_turn"), "STOP")
        self.assertEqual(normalize_bedrock_stop_reason("stop_sequence"), "STOP")
        self.assertEqual(normalize_bedrock_stop_reason("max_tokens"), "MAX_TOKENS")
        self.assertEqual(normalize_bedrock_stop_reason("content_filtered"), "SAFETY")
        self.assertEqual(normalize_bedrock_stop_reason("guardrail_intervened"), "SAFETY")
        self.assertIsNone(normalize_bedrock_stop_reason(None))

    def test_classifies_404_anthropic_use_case_and_403_account_restriction(self):
        mock_http = MagicMock()
        mock_http.post.return_value = _mock_httpx_response(
            404,
            text_body='{"message":"Model use case details have not been submitted for this account."}',
        )
        llm = BedrockLlmProvider(
            api_key="ABSK_dummy_bedrock_token_xyz123==",
            http_client=mock_http,
        )
        res_404 = llm.test_connection()
        self.assertFalse(res_404["success"])
        self.assertEqual(res_404["error_code"], "ANTHROPIC_USE_CASE_REQUIRED")
        self.assertIn("Submit use case details", res_404["detail"])

        mock_http.post.return_value = _mock_httpx_response(
            403,
            text_body='{"message":"anthropic.claude-haiku-5-5 is not available for this account. contact AWS Sales"}',
        )
        res_403 = llm.test_connection()
        self.assertFalse(res_403["success"])
        self.assertEqual(res_403["error_code"], "MODEL_NOT_AVAILABLE_FOR_ACCOUNT")

        mock_http.post.return_value = _mock_httpx_response(
            403,
            text_body='{"message":"Your account is currently being verified. Verification normally takes less than 2 hours."}',
        )
        res_verify = llm.test_connection()
        self.assertFalse(res_verify["success"])
        self.assertEqual(res_verify["error_code"], "AWS_ACCOUNT_VERIFYING")


class TestLoggerSecretMasking(unittest.TestCase):
    def tearDown(self):
        PrivacySanitizingFilter.clear_registered_secrets()

    def test_masks_bedrock_aws_and_runtime_registered_amivoice_secrets(self):
        amivoice_raw = "9f8e7d6c5b4a3210fedcba9876543210"
        bedrock_raw = "ABSKQmVkcm9ja0FQSUtleVRlc3QxMjM0NTY3ODkw=="
        aws_iam_raw = "AKIAIOSFODNN7EXAMPLE"

        PrivacySanitizingFilter.register_secret(amivoice_raw)

        sample = (
            f"Authorization: Bearer {bedrock_raw} | "
            f"standalone={bedrock_raw} | "
            f"amivoice={amivoice_raw} | "
            f"u={amivoice_raw}&d=test | "
            f"iam={aws_iam_raw}"
        )
        sanitized = PrivacySanitizingFilter.sanitize_text(sample)
        self.assertNotIn(amivoice_raw, sanitized)
        self.assertNotIn(bedrock_raw, sanitized)
        self.assertNotIn(aws_iam_raw, sanitized)
        self.assertIn("***[MASKED]", sanitized)


class TestAIClientAndCatalogIntegration(unittest.TestCase):
    def tearDown(self):
        PrivacySanitizingFilter.clear_registered_secrets()

    def test_ai_client_builds_two_stage_provider_for_both_test_and_production(self):
        for env in ("TEST", "PRODUCTION"):
            prof = Profile(
                id=f"p-{env.lower()}",
                name=f"ZDR {env}",
                environment=env,
                provider="amivoice_bedrock",
                model="jp.anthropic.claude-sonnet-4-6",
                region="ap-northeast-1",
                auth_type="dual_api_key",
                credential_ref=f"cred-{env.lower()}",
                stt_engine="-a-medical",
                diarization_enabled=True,
            )
            self.assertTrue(is_two_stage_profile(prof))
            client = AIClient(
                prof,
                stt_api_key="ami_test_key_0123456789",
                llm_api_key="ABSK_test_bedrock_key_0123456789==",
            )
            self.assertIsInstance(client.provider_backend, TwoStageSoapProvider)
            self.assertEqual(
                client.get_actual_endpoint(),
                "acp-api.amivoice.com -> bedrock-runtime.ap-northeast-1.amazonaws.com",
            )
            info = client.get_connection_info()
            self.assertEqual(info["provider"], "amivoice_bedrock")
            self.assertEqual(info["stt_provider"], "amivoice")
            self.assertEqual(info["llm_provider"], "bedrock")
            self.assertEqual(info["region"], "ap-northeast-1")

    def test_model_catalog_includes_amivoice_bedrock_candidates_and_temperature(self):
        data, status, err = load_model_catalog_with_status()
        self.assertEqual(status, "ok", err)
        cands = get_provider_model_candidates("amivoice_bedrock", data)
        self.assertIn("jp.anthropic.claude-sonnet-4-6", cands)
        temp, reason = resolve_temperature_for_model("jp.anthropic.claude-sonnet-4-6", data, status)
        self.assertEqual(temp, 0.0)
        self.assertEqual(reason, "listed_send")

    def test_audio_processor_retains_source_wav_on_provider_api_error(self):
        prof = Profile(
            id="p-prod-zdr",
            name="Prod ZDR",
            environment="PRODUCTION",
            provider="amivoice_bedrock",
            model="jp.anthropic.claude-sonnet-4-6",
            region="ap-northeast-1",
            auth_type="dual_api_key",
            credential_ref="cred-prod-zdr",
        )
        ai = AIClient(
            prof,
            stt_api_key="ami_test_key_0123456789",
            llm_api_key="ABSK_test_bedrock_key_0123456789==",
        )
        processor = AudioProcessor(ai)

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = os.path.join(tmpdir, "rec_20261219_120000_PROD_1234.wav")
            with open(wav_path, "wb") as f:
                f.write(b"RIFF" + b"\x00" * 64)

            mock_validator = MagicMock()
            mock_validator.validate_in_memory.return_value = (
                ProvenanceStatus.VERIFIED_PROD,
                {"verified_pcm": b"\x00" * 3200, "samplerate": 16000, "channels": 1},
            )
            mock_validator.is_transmission_permitted.return_value = True

            def fake_encode(raw_pcm, sr, ch, out_path):
                with open(out_path, "wb") as out_f:
                    out_f.write(b"OggS-fake-opus-payload")
                return 22

            from pathlib import Path

            with patch("audio_processor.get_app_temp_dir", return_value=Path(tmpdir)), \
                 patch("opus_encoder.encode_pcm_to_opus_safe", side_effect=fake_encode), \
                 patch("audio_processor.validate_audio_transmission_size", return_value=(True, "", 22)), \
                 patch.object(
                     ai,
                     "generate_soap_from_audio",
                     side_effect=ProviderApiError(
                         provider="bedrock",
                         message="Anthropic 初回ユースケース申請が必要",
                         detail="詳細",
                         error_code="ANTHROPIC_USE_CASE_REQUIRED",
                         error_type="BedrockUseCaseRequiredError",
                         status_code=404,
                     ),
                 ):
                res = processor.process_audio(
                    wav_path,
                    prompt_text="SOAP指示",
                    validator=mock_validator,
                    current_env="PRODUCTION",
                )

            self.assertFalse(res["success"])
            self.assertEqual(res["error_code"], "ANTHROPIC_USE_CASE_REQUIRED")
            self.assertEqual(res["status_code"], 404)
            self.assertTrue(res["source_retained"])
            self.assertTrue(os.path.exists(wav_path))


if __name__ == "__main__":
    unittest.main()
