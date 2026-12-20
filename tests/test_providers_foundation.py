"""Phase 2A ステップ1: providers/ 土台（共通契約・複数鍵保管・2段階骨格・Gemini互換）の単体テスト。"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from ai_client import AIClient, Profile
from providers import (
    CredentialSlot,
    GeminiSoapProvider,
    LlmProvider,
    LlmResult,
    PipelineType,
    ProfileCredentialStore,
    SoapGenerationRequest,
    SttProvider,
    SttResult,
    TwoStageSoapProvider,
    adapt_system_instruction_for_transcript,
    adapt_user_prompt_for_transcript,
)


class _InMemoryKeyring:
    def __init__(self):
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str):
        return self.data.get((service, account))

    def set_password(self, service: str, account: str, secret: str):
        self.data[(service, account)] = secret

    def delete_password(self, service: str, account: str):
        if (service, account) not in self.data:
            raise KeyError(account)
        del self.data[(service, account)]


class _StubSttProvider(SttProvider):
    def __init__(self, text: str = "[speaker0] 咳が出ます。", speakers=("speaker0", "speaker1")):
        self._text = text
        self._speakers = speakers
        self.calls = []

    def validate_config(self) -> None:
        return None

    def get_endpoint_info(self) -> dict:
        return {
            "provider": "stub_stt",
            "endpoint": "stt.example.jp",
            "engine": "-a-medical",
        }

    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        filename: str = "audio.ogg",
        dictionary_data=None,
        progress_callback=None,
    ) -> SttResult:
        self.calls.append((audio_bytes, mime_type, filename, dictionary_data))
        return SttResult(
            text=self._text,
            raw_text=self._text,
            speakers=self._speakers,
            labeled_token_count=10,
            total_token_count=10,
            engine="-a-medical",
            provider="stub_stt",
            elapsed_sec=1.25,
        )


class _StubLlmProvider(LlmProvider):
    def __init__(self, text: str = "S)\n咳あり\nO)\n特記なし\nA)\n＃咳嗽\nP)\n経過観察", finish_reason: str = "end_turn"):
        self._text = text
        self._finish_reason = finish_reason
        self.calls = []

    def validate_config(self) -> None:
        return None

    def get_endpoint_info(self) -> dict:
        return {
            "provider": "stub_llm",
            "endpoint": "llm.ap-northeast-1.example.jp",
            "region": "ap-northeast-1",
            "model": "jp.anthropic.claude-sonnet-4-6",
        }

    def test_connection(self) -> dict:
        return {"success": True, "message": "接続テスト成功", "detail": "OK"}

    def generate_soap(
        self,
        transcript_text: str,
        *,
        system_instruction: str,
        user_prompt: str,
        dictionary_data=None,
        progress_callback=None,
    ) -> LlmResult:
        self.calls.append((transcript_text, system_instruction, user_prompt, dictionary_data))
        return LlmResult(
            text=self._text,
            finish_reason=self._finish_reason,
            actual_model="jp.anthropic.claude-sonnet-4-6",
            model_match_status="matched",
            input_tokens=1200,
            output_tokens=300,
            provider="stub_llm",
            elapsed_sec=2.5,
        )


class TestProfileCredentialStore(unittest.TestCase):
    def test_primary_and_dual_slots_are_isolated(self):
        kr = _InMemoryKeyring()
        store = ProfileCredentialStore(service_name="MeSA_Test", keyring_module=kr)

        store.set_secret("prof-uuid-1", "ai-studio-key", CredentialSlot.PRIMARY)
        store.set_secret("prof-uuid-1", "amivoice-key", CredentialSlot.STT)
        store.set_secret("prof-uuid-1", "bedrock-key", CredentialSlot.LLM)

        # PRIMARY は既存互換のためサフィックスなし
        self.assertEqual(kr.get_password("MeSA_Test", "prof-uuid-1"), "ai-studio-key")
        self.assertEqual(kr.get_password("MeSA_Test", "prof-uuid-1:stt"), "amivoice-key")
        self.assertEqual(kr.get_password("MeSA_Test", "prof-uuid-1:llm"), "bedrock-key")

        self.assertEqual(store.get_secret("prof-uuid-1", CredentialSlot.PRIMARY), "ai-studio-key")
        self.assertEqual(store.get_secret("prof-uuid-1", CredentialSlot.STT), "amivoice-key")
        self.assertEqual(store.get_secret("prof-uuid-1", CredentialSlot.LLM), "bedrock-key")
        self.assertEqual(
            store.get_secret("prof-uuid-1", CredentialSlot.LLM, override="override-key"),
            "override-key",
        )

        collected = store.collect_secrets_for_refs(["prof-uuid-1"])
        self.assertEqual(set(collected), {"ai-studio-key", "amivoice-key", "bedrock-key"})

        store.delete_all_for_profile("prof-uuid-1")
        self.assertFalse(store.has_secret("prof-uuid-1", CredentialSlot.PRIMARY))
        self.assertFalse(store.has_secret("prof-uuid-1", CredentialSlot.STT))
        self.assertFalse(store.has_secret("prof-uuid-1", CredentialSlot.LLM))

    def test_set_empty_secret_deletes_existing_entry(self):
        kr = _InMemoryKeyring()
        store = ProfileCredentialStore(service_name="MeSA_Test", keyring_module=kr)
        store.set_secret("prof-uuid-2", "secret-val", CredentialSlot.STT)
        self.assertTrue(store.has_secret("prof-uuid-2", CredentialSlot.STT))
        store.set_secret("prof-uuid-2", "   ", CredentialSlot.STT)
        self.assertFalse(store.has_secret("prof-uuid-2", CredentialSlot.STT))


class TestTwoStageSoapProvider(unittest.TestCase):
    def test_two_stage_pipeline_executes_stt_then_llm_with_progress_and_prompt_adaptation(self):
        prof = Profile(
            id="p-zdr",
            name="ZDR",
            environment="PRODUCTION",
            provider="amivoice_bedrock",
            model="jp.anthropic.claude-sonnet-4-6",
            region="ap-northeast-1",
            auth_type="dual_api_key",
            credential_ref="cred-zdr",
            stt_provider="amivoice",
            llm_provider="bedrock",
        )
        stt = _StubSttProvider()
        llm = _StubLlmProvider()
        provider = TwoStageSoapProvider(prof, stt, llm)

        self.assertEqual(provider.pipeline_type, PipelineType.TWO_STAGE)
        self.assertEqual(provider.get_actual_endpoint(), "stt.example.jp -> llm.ap-northeast-1.example.jp")
        info = provider.get_connection_info()
        self.assertEqual(info["stt_provider"], "stub_stt")
        self.assertEqual(info["llm_provider"], "stub_llm")
        self.assertEqual(info["region"], "ap-northeast-1")

        phases = []
        req = SoapGenerationRequest(
            audio_bytes=b"OggS-dummy",
            mime_type="audio/ogg",
            filename="sample.ogg",
            system_instruction=(
                "以下の音声を元に、記録の下書きを作成してください。\n"
                "・音声に含まれていない事実や情報を付け加えないでください。\n"
                "・また聞き取れたが一部不明瞭などの場合は必ず（不明瞭部分あり要確認）とコメントを入れてください。不明である理由や、音声に情報がなかったことについての説明は不要です。"
            ),
            user_prompt="添付した【診察時の音声データ】を解析し、SOAPフォーマットで要約してください。",
            dictionary_data={"enabled": True, "terms": [{"canonical": "レルベア", "readings": ["れるべあ"]}]},
            progress_callback=lambda ph, msg: phases.append(ph),
        )

        res = provider.generate_soap_from_audio(req)
        self.assertTrue(res["success"])
        self.assertIn("S)", res["text"])
        self.assertEqual(res["finish_reason"], "end_turn")
        self.assertEqual(res["input_tokens"], 1200)
        self.assertEqual(res["output_tokens"], 300)
        self.assertEqual(res["stt_speakers"], ["speaker0", "speaker1"])
        self.assertEqual(phases, ["stt_waiting", "llm_waiting", "completed"])

        # テキスト入力向け読み替え後も安全ルールが維持されていること
        _, sent_sys, sent_user, sent_dict = llm.calls[0]
        self.assertIn("文字起こしテキスト", sent_sys)
        self.assertIn("（不明瞭部分あり要確認）", sent_sys)
        self.assertIn("以下に示す【診察時の文字起こしテキスト】を解析し", sent_user)
        self.assertEqual(sent_dict["terms"][0]["canonical"], "レルベア")

    def test_empty_transcript_fails_safely(self):
        prof = Profile("p1", "ZDR", "TEST", "amivoice_bedrock", "jp.anthropic.claude-sonnet-4-6", "ap-northeast-1", "dual_api_key", "c1")
        provider = TwoStageSoapProvider(prof, _StubSttProvider(text="   "), _StubLlmProvider())
        res = provider.generate_soap_from_audio(
            SoapGenerationRequest(
                audio_bytes=b"OggS",
                mime_type="audio/ogg",
                filename="empty.ogg",
                system_instruction="sys",
                user_prompt="usr",
            )
        )
        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "EMPTY_TRANSCRIPT")

    def test_non_stop_finish_reason_fails_safely(self):
        prof = Profile("p1", "ZDR", "TEST", "amivoice_bedrock", "jp.anthropic.claude-sonnet-4-6", "ap-northeast-1", "dual_api_key", "c1")
        provider = TwoStageSoapProvider(prof, _StubSttProvider(), _StubLlmProvider(finish_reason="max_tokens"))
        res = provider.generate_soap_from_audio(
            SoapGenerationRequest(
                audio_bytes=b"OggS",
                mime_type="audio/ogg",
                filename="cut.ogg",
                system_instruction="sys",
                user_prompt="usr",
            )
        )
        self.assertFalse(res["success"])
        self.assertEqual(res["finish_reason"], "max_tokens")
        self.assertEqual(res["error_code"], "API_ERROR")
        self.assertEqual(res["error_type"], "ProviderApiError")
        self.assertEqual(res["error_category"], "API_ERROR")

    def test_empty_llm_response_sets_standard_error_keys(self):
        prof = Profile("p1", "ZDR", "TEST", "amivoice_bedrock", "jp.anthropic.claude-sonnet-4-6", "ap-northeast-1", "dual_api_key", "c1")
        provider = TwoStageSoapProvider(prof, _StubSttProvider(), _StubLlmProvider(text="   "))
        res = provider.generate_soap_from_audio(
            SoapGenerationRequest(
                audio_bytes=b"OggS",
                mime_type="audio/ogg",
                filename="blank_llm.ogg",
                system_instruction="sys",
                user_prompt="usr",
            )
        )
        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "API_ERROR")
        self.assertEqual(res["error_type"], "ProviderApiError")
        self.assertEqual(res["error_category"], "API_ERROR")

    def test_stage_timeout_and_dynamic_test_connection_labels(self):
        import httpx
        from providers.base import ProviderApiError

        class _TimeoutStt(_StubSttProvider):
            def transcribe(self, *args, **kwargs):
                raise httpx.TimeoutException("stt timeout")

        class _FailLlm(_StubLlmProvider):
            def test_connection(self):
                return {"success": False, "message": "ng", "detail": "llm err"}

        class _OkPingStt(_StubSttProvider):
            def test_connection(self):
                return {"success": True, "detail": "stub_stt: OK"}

        prof = Profile("p1", "LAN", "TEST", "amivoice_bedrock", "jp.anthropic.claude-sonnet-4-6", "ap-northeast-1", "dual_api_key", "c1")
        p1 = TwoStageSoapProvider(prof, _TimeoutStt(), _StubLlmProvider())
        with self.assertRaises(ProviderApiError) as ctx:
            p1.generate_soap_from_audio(
                SoapGenerationRequest(
                    audio_bytes=b"OggS",
                    mime_type="audio/ogg",
                    filename="to.ogg",
                    system_instruction="sys",
                    user_prompt="usr",
                )
            )
        self.assertEqual(ctx.exception.error_code, "TIMEOUT")
        self.assertIn("第1段階", ctx.exception.detail)

        p2 = TwoStageSoapProvider(prof, _OkPingStt(), _FailLlm())
        conn = p2.test_connection()
        self.assertFalse(conn["success"])
        self.assertIn("stub_stt", conn["detail"])
        self.assertIn("stub_llm", conn["detail"])
        self.assertNotIn("AmiVoice", conn["detail"])
        self.assertNotIn("Amazon Bedrock", conn["detail"])

    def test_prompt_adaptation_adds_speaker_rule_and_converts_real_system_prompt(self):
        from pathlib import Path
        import re
        from providers.two_stage import adapt_system_instruction_for_transcript

        ap_src = (Path(__file__).resolve().parent.parent / "audio_processor.py").read_text(encoding="utf-8")
        m = re.search(r"system_instruction = \((.*?)\n            \)", ap_src, re.DOTALL)
        self.assertIsNotNone(m)
        real_sys = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))).encode("utf-8").decode("unicode_escape").encode("latin1").decode("utf-8")
        adapted = adapt_system_instruction_for_transcript(real_sys)

        self.assertIn("[speaker0]", adapted)
        self.assertIn("仮ラベル文字列自体は SOAP 下書きへ絶対に出力しないでください", adapted)
        self.assertNotIn("以下の音声を元に", adapted)
        self.assertNotIn("音声に含まれていない事実", adapted)
        self.assertNotIn("音声内で確認できるプロブレム", adapted)
        self.assertNotIn("音声内でAIへ指示する発言", adapted)


class TestAIClientGeminiAdapterCompatibility(unittest.TestCase):
    def test_ai_client_delegates_to_gemini_provider_and_syncs_client_property(self):
        prof = Profile(
            id="p-test",
            name="Test Studio",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.8-flash",
            region="",
            auth_type="api_key",
            credential_ref="cred-test",
        )
        mock_sdk = MagicMock()
        with patch("ai_client.genai.Client", return_value=mock_sdk):
            ai = AIClient(prof, api_key="dummy-key")

        self.assertIsInstance(ai.provider_backend, GeminiSoapProvider)
        self.assertIs(ai.client, mock_sdk)

        replacement_sdk = MagicMock()
        ai.client = replacement_sdk
        self.assertIs(ai.provider_backend.client, replacement_sdk)
        self.assertEqual(ai.get_actual_endpoint(), "generativelanguage.googleapis.com")


if __name__ == "__main__":
    unittest.main()
