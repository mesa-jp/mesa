"""Step 2B 単体テスト: AmiVoice 適応的セグメント分割・timestamp_mapper・TwoStageSoapProvider 統合。"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from providers.amivoice_stt import AmiVoiceSttProvider, format_amivoice_transcript
from providers.base import (
    LlmProvider,
    LlmResult,
    SoapGenerationRequest,
    SttProvider,
    SttResult,
    UtteranceSegment,
)
from providers.timestamp_mapper import (
    build_timestamp_prompt_instruction,
    format_ms_to_timestamp,
    format_numbered_transcript,
    has_usable_timestamps,
    map_utterance_refs_to_timestamps,
    strip_timestamps_for_clipboard,
)
from providers.two_stage import TwoStageSoapProvider


class _StubSttProvider(SttProvider):
    def __init__(self, result: SttResult):
        self._result = result

    def validate_config(self) -> None:
        return None

    def get_endpoint_info(self) -> dict:
        return {"provider": "amivoice", "endpoint": "acp-api.amivoice.com", "nolog": True, "engine": "-a-medical"}

    def transcribe(self, audio_bytes, **kwargs) -> SttResult:
        return self._result


class _CapturingLlmProvider(LlmProvider):
    def __init__(self, reply_text: str):
        self._reply_text = reply_text
        self.last_transcript: str = ""
        self.last_system: str = ""
        self.last_user: str = ""

    def validate_config(self) -> None:
        return None

    def get_endpoint_info(self) -> dict:
        return {"provider": "bedrock", "endpoint": "bedrock-runtime.ap-northeast-1.amazonaws.com", "region": "ap-northeast-1", "model": "jp.anthropic.claude-sonnet-4-6"}

    def test_connection(self) -> dict:
        return {"success": True}

    def generate_soap(self, transcript_text: str, *, system_instruction: str, user_prompt: str, **kwargs) -> LlmResult:
        self.last_transcript = transcript_text
        self.last_system = system_instruction
        self.last_user = user_prompt
        return LlmResult(
            text=self._reply_text,
            finish_reason="STOP",
            actual_model="jp.anthropic.claude-sonnet-4-6",
            model_match_status="match",
            provider="bedrock",
        )


class TestAmiVoiceAdaptiveSegmentation(unittest.TestCase):
    def test_splits_by_speaker_silence_gap_and_long_turn_while_preserving_text(self):
        payload = {
            "text": "今日はどうされましたか昨夜から熱があります38度2分でしたお薬を出します",
            "results": [
                {
                    "tokens": [
                        {"written": "今日は", "starttime": 500, "endtime": 900, "label": "speaker0"},
                        {"written": "どうされましたか", "starttime": 950, "endtime": 1800, "label": "speaker0"},
                        # 話者切替 -> #2
                        {"written": "昨夜から", "starttime": 2100, "endtime": 2700, "label": "speaker1"},
                        {"written": "熱があります", "starttime": 2750, "endtime": 3500, "label": "speaker1"},
                        # 同一話者だが無音ギャップ 1,500ms (>= 1200ms) -> #3
                        {"written": "38度2分でした", "starttime": 5000, "endtime": 6200, "label": "speaker1"},
                        # 話者切替 -> #4
                        {"written": "お薬を出します", "starttime": 6500, "endtime": 7400, "label": "speaker0"},
                    ]
                }
            ],
        }
        res = format_amivoice_transcript(payload, diarization_enabled=True)

        # 既存互換の SttResult.text が崩れていないこと
        self.assertIn("[speaker0] 今日はどうされましたか", res.text)
        self.assertIn("[speaker1] 昨夜から熱があります38度2分でした", res.text)

        # セグメントは 4 つに分割され、各 start_ms が正確であること
        self.assertEqual(len(res.segments), 4)
        self.assertEqual([(s.index, s.speaker, s.start_ms, s.text) for s in res.segments], [
            (1, "speaker0", 500, "今日はどうされましたか"),
            (2, "speaker1", 2100, "昨夜から熱があります"),
            (3, "speaker1", 5000, "38度2分でした"),
            (4, "speaker0", 6500, "お薬を出します"),
        ])

    def test_diarization_off_still_segments_by_silence_and_hard_duration(self):
        # 話者分離 OFF かつ句点なしの長発話でもハード時間上限 (20s) / 無音ギャップで細分化される
        tokens = [
            {"written": "最初の発話", "starttime": 1000, "endtime": 2000},
            {"written": "続きの発話", "starttime": 2200, "endtime": 3000},
            # 2.5秒の無音ギャップ -> #2
            {"written": "次の話題です", "starttime": 5500, "endtime": 6500},
            # 21秒経過 (句点なし長発話) -> #3
            {"written": "後半の重要な数値", "starttime": 26500, "endtime": 27500},
        ]
        payload = {"text": "最初の発話続きの発話次の話題です後半の重要な数値", "results": [{"tokens": tokens}]}
        res = format_amivoice_transcript(payload, diarization_enabled=False)

        self.assertEqual(res.text, payload["text"])
        self.assertEqual(len(res.segments), 3)
        self.assertEqual(res.segments[0].speaker, "")
        self.assertEqual(res.segments[0].start_ms, 1000)
        self.assertEqual(res.segments[1].start_ms, 5500)
        self.assertEqual(res.segments[2].start_ms, 26500)

    def test_handles_missing_or_invalid_timestamps_gracefully(self):
        payload = {
            "text": "異常値混在テスト",
            "results": [
                {
                    "tokens": [
                        {"written": "異常", "starttime": -100, "endtime": "nan", "label": "speaker0"},
                        {"written": "値", "starttime": True, "endtime": None, "label": "speaker0"},
                        {"written": "混在", "starttime": "1250", "endtime": 1800.4, "label": "speaker1"},
                        {"written": "テスト", "starttime": None, "endtime": None, "label": "speaker1"},
                    ]
                }
            ],
        }
        res = format_amivoice_transcript(payload, diarization_enabled=True)
        self.assertEqual(len(res.segments), 2)
        self.assertIsNone(res.segments[0].start_ms)
        self.assertEqual(res.segments[1].start_ms, 1250)
        self.assertEqual(res.segments[1].end_ms, 1800)


class TestTimestampMapper(unittest.TestCase):
    def test_format_ms_supports_over_60_minutes_and_floors_seconds(self):
        self.assertEqual(format_ms_to_timestamp(-500), "[00:00]")
        self.assertEqual(format_ms_to_timestamp(0), "[00:00]")
        self.assertEqual(format_ms_to_timestamp(83999), "[01:23]")
        self.assertEqual(format_ms_to_timestamp(3600000), "[60:00]")
        self.assertEqual(format_ms_to_timestamp(6309500), "[105:09]")

    def test_maps_left_aligned_format_handles_multi_refs_invalid_refs_drift_and_headings(self):
        segments = (
            UtteranceSegment(index=1, text="昨夜から38.2℃", start_ms=12400, end_ms=15000, speaker="speaker1"),
            UtteranceSegment(index=2, text="咳と痰が続きます", start_ms=83500, end_ms=86000, speaker="speaker1"),
            UtteranceSegment(index=3, text="時刻欠損セグメント", start_ms=None, end_ms=None, speaker="speaker0"),
            UtteranceSegment(index=4, text="105分目の処方説明", start_ms=6309000, end_ms=6315000, speaker="speaker0"),
        )
        llm_soap = "\n".join(
            [
                "【診察時間】10:00〜11:45",
                "[#1] S)",
                "[#1][#2] - 昨夜から38.2℃の発熱あり",
                "- 咳と痰が続く（不明瞭部分あり要確認） [#2, #4]",
                "[#999] - 存在しない番号だけの行",
                "[#3] - 時刻欠損セグメント参照行",
                "[#999, #4] - 朝 10:30 に内服する方針",
                "［＃2］ - 全角括弧参照テスト",
                "A)",
                "＃急性上気道炎：",
            ]
        )

        mapped = map_utterance_refs_to_timestamps(llm_soap, segments)

        expected_lines = [
            "【診察時間】10:00〜11:45",
            "S)",
            "[00:12]\t- 昨夜から38.2℃の発熱あり",
            "[01:23]\t- 咳と痰が続く（不明瞭部分あり要確認）",
            "- 存在しない番号だけの行",
            "- 時刻欠損セグメント参照行",
            "[105:09]\t- 朝 10:30 に内服する方針",
            "[01:23]\t- 全角括弧参照テスト",
            "A)",
            "＃急性上気道炎：",
        ]
        self.assertEqual(mapped.display_text.splitlines(), expected_lines)
        self.assertEqual(mapped.mapped_line_count, 4)
        # #999 (2回) + #3 (時刻欠損1回) = 3件の無効参照を安全除去
        self.assertEqual(mapped.dropped_invalid_refs, 3)
        self.assertAlmostEqual(mapped.timestamp_map["[00:12]"], 12.4, places=3)
        self.assertAlmostEqual(mapped.timestamp_map["[01:23]"], 83.5, places=3)
        self.assertAlmostEqual(mapped.timestamp_map["[105:09]"], 6309.0, places=3)
        self.assertNotIn("[00:00]", mapped.timestamp_map)

    def test_strip_timestamps_for_clipboard_preserves_medical_times_and_brackets(self):
        displayed = "\n".join(
            [
                "【診察時間】09:15〜09:22 [診察時間: 約7分]",
                "S)",
                "[00:12]\t- 昨夜 21:30 から38.2℃の発熱",
                "[01:23] - 手編集でタブが半角スペースになった行",
                "[01:23]|- 旧パイプ形式の行も互換除去",
                "  [105:09]\t- 朝 10:30 と [18:00] に内服（不明瞭部分あり要確認）",
                "O)",
                "- [10:30] 測定 SpO2 98%（行頭以外の角括弧時刻は残す）",
                "[10:30]時点で37.5℃（直後に空白やタブが無い角括弧は残す）",
                "P)",
                "- ロキソニン 60mg 1回1錠",
            ]
        )
        cleaned = strip_timestamps_for_clipboard(displayed)
        expected = "\n".join(
            [
                "【診察時間】09:15〜09:22 [診察時間: 約7分]",
                "S)",
                "- 昨夜 21:30 から38.2℃の発熱",
                "- 手編集でタブが半角スペースになった行",
                "- 旧パイプ形式の行も互換除去",
                "- 朝 10:30 と [18:00] に内服（不明瞭部分あり要確認）",
                "O)",
                "- [10:30] 測定 SpO2 98%（行頭以外の角括弧時刻は残す）",
                "[10:30]時点で37.5℃（直後に空白やタブが無い角括弧は残す）",
                "P)",
                "- ロキソニン 60mg 1回1錠",
            ]
        )
        self.assertEqual(cleaned, expected)


class TestTwoStageTimestampIntegration(unittest.TestCase):
    def _make_stt_result(self, *, with_times: bool = True) -> SttResult:
        segs = (
            UtteranceSegment(
                index=1,
                text="今日はどうされましたか",
                start_ms=1000 if with_times else None,
                end_ms=2500 if with_times else None,
                speaker="speaker0",
            ),
            UtteranceSegment(
                index=2,
                text="昨日から喉が痛いです",
                start_ms=3200 if with_times else None,
                end_ms=5000 if with_times else None,
                speaker="speaker1",
            ),
        )
        return SttResult(
            text="[speaker0] 今日はどうされましたか\n[speaker1] 昨日から喉が痛いです",
            raw_text="今日はどうされましたか昨日から喉が痛いです",
            speakers=("speaker0", "speaker1"),
            labeled_token_count=4,
            total_token_count=4,
            provider="amivoice",
            segments=segs,
        )

    def test_default_disabled_keeps_existing_prompt_and_output_unchanged(self):
        stt = _StubSttProvider(self._make_stt_result(with_times=True))
        llm = _CapturingLlmProvider("S)\n- 昨日から咽頭痛あり")
        profile = MagicMock(provider="amivoice_bedrock", model="jp.anthropic.claude-sonnet-4-6", environment="PRODUCTION")

        provider = TwoStageSoapProvider(profile, stt, llm)
        req = SoapGenerationRequest(
            audio_bytes=b"OggS-dummy",
            mime_type="audio/ogg",
            filename="sample.ogg",
            system_instruction="固定システム指示",
            user_prompt="ユーザー指示",
            # enable_timestamps は既定 False
        )
        out = provider.generate_soap_from_audio(req)

        self.assertTrue(out["success"])
        self.assertFalse(out["has_timestamps"])
        self.assertEqual(out["timestamp_map"], {})
        self.assertNotIn("[#1]", llm.last_transcript)
        self.assertNotIn("根拠発話番号の付与ルール", llm.last_system)
        self.assertEqual(out["text"], "S)\n- 昨日から咽頭痛あり")

    def test_enabled_injects_numbered_transcript_and_maps_left_aligned_timestamps(self):
        stt = _StubSttProvider(self._make_stt_result(with_times=True))
        llm = _CapturingLlmProvider("S)\n[#2] - 昨日から咽頭痛あり\n[#999] - 不明番号付き行")
        profile = MagicMock(provider="amivoice_bedrock", model="jp.anthropic.claude-sonnet-4-6", environment="PRODUCTION")

        provider = TwoStageSoapProvider(profile, stt, llm)
        req = SoapGenerationRequest(
            audio_bytes=b"OggS-dummy",
            mime_type="audio/ogg",
            filename="sample.ogg",
            system_instruction="固定システム指示",
            user_prompt="ユーザー指示",
            enable_timestamps=True,
        )
        out = provider.generate_soap_from_audio(req)

        self.assertTrue(out["success"])
        self.assertTrue(out["has_timestamps"])
        self.assertIn("[#1][speaker0] 今日はどうされましたか", llm.last_transcript)
        self.assertIn("[#2][speaker1] 昨日から喉が痛いです", llm.last_transcript)
        self.assertIn("根拠発話番号の付与ルール", llm.last_system)
        self.assertEqual(
            out["text"],
            "S)\n[00:03]\t- 昨日から咽頭痛あり\n- 不明番号付き行",
        )
        self.assertAlmostEqual(out["timestamp_map"]["[00:03]"], 3.2, places=3)
        self.assertEqual(out["timestamp_mapped_lines"], 1)
        self.assertEqual(out["timestamp_dropped_refs"], 1)

    def test_enabled_without_usable_timestamps_falls_back_cleanly(self):
        stt = _StubSttProvider(self._make_stt_result(with_times=False))
        llm = _CapturingLlmProvider("S)\n- 昨日から咽頭痛あり")
        profile = MagicMock(provider="amivoice_bedrock", model="jp.anthropic.claude-sonnet-4-6", environment="PRODUCTION")

        provider = TwoStageSoapProvider(profile, stt, llm)
        req = SoapGenerationRequest(
            audio_bytes=b"OggS-dummy",
            mime_type="audio/ogg",
            filename="sample.ogg",
            system_instruction="固定システム指示",
            user_prompt="ユーザー指示",
            enable_timestamps=True,
        )
        out = provider.generate_soap_from_audio(req)

        self.assertTrue(out["success"])
        self.assertFalse(out["has_timestamps"])
        self.assertEqual(out["timestamp_map"], {})
        self.assertNotIn("根拠発話番号の付与ルール", llm.last_system)


if __name__ == "__main__":
    unittest.main()
