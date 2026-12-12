"""
tests/test_audio_processor_validation_enforcement.py
MeSA Phase 4 Stage 4: ISSUE-C12 AudioProcessor.process_audio()
無検証送信フォールバック完全遮断・厳格バリデーション検証テストスイート
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from audio_processor import AudioProcessor
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from safe_wave_writer import SafeWaveWriter


class TestAudioProcessorValidationEnforcement(unittest.TestCase):
    """AudioProcessor.process_audio() における真正性検証強制・フォールバック遮断テスト"""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_c12_test_")
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.test_dir
        self.dummy_key = b"\x01" * 32
        self.dummy_key_id = b"\x02" * 8
        self.validator = AudioProvenanceValidator(self.dummy_key, self.dummy_key_id)

        # Mock AI Client
        self.mock_client = MagicMock()
        self.mock_client.profile.model = "gemini-3.5-flash-lite"
        self.mock_cand = MagicMock()
        self.mock_cand.finish_reason = "STOP"
        self.mock_resp = MagicMock(text="## SOAP 生成結果", candidates=[self.mock_cand])
        self.mock_client.client.models.generate_content.return_value = self.mock_resp
        self.processor = AudioProcessor(self.mock_client)

    def tearDown(self):
        import shutil

        if self.orig_localapp:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _create_signed_wav(
        self,
        filename: str = "20261103_100000-20261103_100005_TEST_abcdef01.wav",
        env: str = "TEST",
        pcm_data: bytes = b"\x00\x00" * 8000,
        samplerate: int = 16000,
        channels: int = 1,
    ) -> str:
        wav_path = os.path.join(self.test_dir, filename)
        writer = SafeWaveWriter(
            wav_path, channels=channels, samplerate=samplerate, sampwidth=2
        )
        writer.write_frames(pcm_data)
        writer.close(
            env=env,
            key_info={"hmac_key": self.dummy_key, "key_id": self.dummy_key_id},
        )
        return wav_path

    # =========================================================================
    # 1. validator 未指定時の拒否 (VALIDATOR_MISSING)
    # =========================================================================
    def test_01_validator_none_rejected(self):
        """validator=None の場合、無検証送信フォールバックを行わず即座に拒否すること"""
        wav_path = self._create_signed_wav()

        res = self.processor.process_audio(
            wav_path,
            prompt_text="SOAP 指示",
            validator=None,
            current_env="TEST",
        )

        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("status"), "VALIDATOR_MISSING")
        self.assertIn("validator", res.get("message", ""))
        self.assertTrue(res.get("source_retained"))
        self.assertIsNone(res.get("finish_reason"))
        self.mock_client.client.models.generate_content.assert_not_called()
        self.assertTrue(os.path.exists(wav_path))

    # =========================================================================
    # 2. validator インターフェース不適合の拒否 (INVALID_VALIDATOR)
    # =========================================================================
    def test_02_validator_missing_required_methods(self):
        """validate_in_memory または is_transmission_permitted が欠落している場合拒否すること"""
        wav_path = self._create_signed_wav()

        # A. validate_in_memory がない
        bad_val_a = MagicMock(spec=[])
        res_a = self.processor.process_audio(
            wav_path,
            validator=bad_val_a,
            current_env="TEST",
        )
        self.assertFalse(res_a.get("success"))
        self.assertEqual(res_a.get("status"), "INVALID_VALIDATOR")
        self.mock_client.client.models.generate_content.assert_not_called()

        # B. is_transmission_permitted がない
        bad_val_b = MagicMock()
        del bad_val_b.is_transmission_permitted
        res_b = self.processor.process_audio(
            wav_path,
            validator=bad_val_b,
            current_env="TEST",
        )
        self.assertFalse(res_b.get("success"))
        self.assertEqual(res_b.get("status"), "INVALID_VALIDATOR")
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 3. validate_in_memory 戻り値構造不正の拒否 (INVALID_VALIDATION_RESULT)
    # =========================================================================
    def test_03_validator_validate_in_memory_invalid_tuple(self):
        """validate_in_memory が2要素タプルを返さない場合拒否すること"""
        wav_path = self._create_signed_wav()

        for invalid_ret in [
            None,
            "VERIFIED_TEST",
            (ProvenanceStatus.VERIFIED_TEST,),  # 1要素タプル
            (ProvenanceStatus.VERIFIED_TEST, {}, "extra"),  # 3要素タプル
            [ProvenanceStatus.VERIFIED_TEST, {}],  # リスト (タプルでない)
        ]:
            mock_val = MagicMock()
            mock_val.validate_in_memory.return_value = invalid_ret
            mock_val.is_transmission_permitted.return_value = True

            res = self.processor.process_audio(
                wav_path,
                validator=mock_val,
                current_env="TEST",
            )
            self.assertFalse(res.get("success"))
            self.assertEqual(res.get("status"), "INVALID_VALIDATION_RESULT")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 4. validate_in_memory 未知ステータスの拒否 (UNKNOWN_STATUS)
    # =========================================================================
    def test_04_validator_validate_in_memory_unknown_status(self):
        """validate_in_memory の status が ProvenanceStatus 以外の場合拒否すること"""
        wav_path = self._create_signed_wav()

        for bad_status in ["VERIFIED_TEST", "OK", 123, None, object()]:
            mock_val = MagicMock()
            mock_val.validate_in_memory.return_value = (bad_status, {})
            mock_val.is_transmission_permitted.return_value = True

            res = self.processor.process_audio(
                wav_path,
                validator=mock_val,
                current_env="TEST",
            )
            self.assertFalse(res.get("success"))
            self.assertEqual(res.get("status"), "UNKNOWN_STATUS")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 5. validate_in_memory details 辞書型違反の拒否 (INVALID_DETAILS)
    # =========================================================================
    def test_05_validator_validate_in_memory_invalid_details(self):
        """validate_in_memory の details が dict でない場合拒否すること"""
        wav_path = self._create_signed_wav()

        for bad_details in [None, "details_string", [1, 2, 3], 123]:
            mock_val = MagicMock()
            mock_val.validate_in_memory.return_value = (
                ProvenanceStatus.VERIFIED_TEST,
                bad_details,
            )
            mock_val.is_transmission_permitted.return_value = True

            res = self.processor.process_audio(
                wav_path,
                validator=mock_val,
                current_env="TEST",
            )
            self.assertFalse(res.get("success"))
            self.assertEqual(res.get("status"), "INVALID_DETAILS")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 6. validate_in_memory 内の例外発生 (VALIDATION_EXCEPTION)
    # =========================================================================
    def test_06_validator_validate_in_memory_raises_exception(self):
        """validate_in_memory が例外を送出した場合、安全に遮断すること"""
        wav_path = self._create_signed_wav()

        mock_val = MagicMock()
        mock_val.validate_in_memory.side_effect = RuntimeError(
            "Unexpected crypto failure"
        )
        mock_val.is_transmission_permitted.return_value = True

        res = self.processor.process_audio(
            wav_path,
            validator=mock_val,
            current_env="TEST",
        )
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("status"), "VALIDATION_EXCEPTION")
        self.assertIn("Unexpected crypto failure", res.get("detail", ""))
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 7. is_transmission_permitted 内の例外発生 (PERMISSION_CHECK_EXCEPTION)
    # =========================================================================
    def test_07_validator_is_transmission_permitted_raises_exception(self):
        """is_transmission_permitted が例外を送出した場合、安全に遮断すること"""
        wav_path = self._create_signed_wav()

        mock_val = MagicMock()
        mock_val.validate_in_memory.return_value = (
            ProvenanceStatus.VERIFIED_TEST,
            {"verified_pcm": b"\x00\x00" * 100, "samplerate": 16000, "channels": 1},
        )
        mock_val.is_transmission_permitted.side_effect = ValueError(
            "Policy engine crash"
        )

        res = self.processor.process_audio(
            wav_path,
            validator=mock_val,
            current_env="TEST",
        )
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("status"), "PERMISSION_CHECK_EXCEPTION")
        self.assertIn("Policy engine crash", res.get("detail", ""))
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 8. is_transmission_permitted 戻り値厳格判定 (bool の True のみ許可)
    # =========================================================================
    def test_08_validator_is_transmission_permitted_non_bool_true(self):
        """is_transmission_permitted が厳密に bool の True 以外 (1, "True", None, False) を返した場合は遮断すること"""
        wav_path = self._create_signed_wav()

        for non_true_val in [1, "True", [True], None, False]:
            mock_val = MagicMock()
            mock_val.validate_in_memory.return_value = (
                ProvenanceStatus.VERIFIED_TEST,
                {
                    "verified_pcm": b"\x00\x00" * 100,
                    "samplerate": 16000,
                    "channels": 1,
                    "reason": "Non-True test",
                },
            )
            mock_val.is_transmission_permitted.return_value = non_true_val

            res = self.processor.process_audio(
                wav_path,
                validator=mock_val,
                current_env="TEST",
            )
            self.assertFalse(
                res.get("success"),
                f"戻り値 {repr(non_true_val)} では送信が遮断されること",
            )
            self.assertEqual(res.get("status"), "VERIFIED_TEST")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 9. current_env の完全一致検証 (INVALID_ENVIRONMENT)
    # =========================================================================
    def test_09_invalid_environment_rejected(self):
        """current_env が 'TEST' または 'PRODUCTION' に完全一致しない場合拒否すること"""
        wav_path = self._create_signed_wav()

        for bad_env in [
            "test",
            "production",
            "TESTING",
            "PROD",
            "UNKNOWN",
            "",
            None,
            "DEVELOPMENT",
            123,
        ]:
            res = self.processor.process_audio(
                wav_path,
                validator=self.validator,
                current_env=bad_env,
            )
            self.assertFalse(
                res.get("success"), f"不正環境 {repr(bad_env)} では拒否されること"
            )
            self.assertEqual(res.get("status"), "INVALID_ENVIRONMENT")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 10. 環境不一致（クロス環境送信）の遮断
    # =========================================================================
    def test_10_cross_environment_transmission_rejected(self):
        """VERIFIED_PROD 音声の TEST 送信、および VERIFIED_TEST 音声の PRODUCTION 送信が遮断されること"""
        prod_wav = self._create_signed_wav(
            filename="20261103_100100-20261103_100105_PROD_11112222.wav",
            env="PRODUCTION",
        )
        test_wav = self._create_signed_wav(
            filename="20261103_100200-20261103_100205_TEST_33334444.wav",
            env="TEST",
        )

        # A. PROD音声をTEST環境で送信 -> 拒否
        res_prod_in_test = self.processor.process_audio(
            prod_wav,
            validator=self.validator,
            current_env="TEST",
        )
        self.assertFalse(res_prod_in_test.get("success"))
        self.assertEqual(res_prod_in_test.get("status"), "VERIFIED_PROD")
        self.mock_client.client.models.generate_content.assert_not_called()

        # B. TEST音声をPROD環境で送信 -> 拒否
        res_test_in_prod = self.processor.process_audio(
            test_wav,
            validator=self.validator,
            current_env="PRODUCTION",
        )
        self.assertFalse(res_test_in_prod.get("success"))
        self.assertEqual(res_test_in_prod.get("status"), "VERIFIED_TEST")
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 11. 改ざん音声 (TAMPERED) の全環境・全経路遮断
    # =========================================================================
    def test_11_tampered_audio_rejected_everywhere(self):
        """TAMPERED 音声はいかなる環境・経路（同意フラグ問わず）でも拒否されること"""
        tampered_wav = self._create_signed_wav(
            filename="20261103_100300-20261103_100305_TEST_55556666.wav",
            env="TEST",
        )
        # 意図的に波形データを改ざん
        with open(tampered_wav, "r+b") as f:
            f.seek(50)
            f.write(b"\xff\xff\xff\xff")

        for env in ("TEST", "PRODUCTION"):
            for consented in (False, True):
                for is_ext in (False, True):
                    res = self.processor.process_audio(
                        tampered_wav,
                        validator=self.validator,
                        current_env=env,
                        user_consented=consented,
                        is_external=is_ext,
                    )
                    self.assertFalse(
                        res.get("success"),
                        f"TAMPERED 音声は env={env}, consented={consented}, is_ext={is_ext} で拒否されること",
                    )
                    self.assertEqual(res.get("status"), "TAMPERED")
                    self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 12. 内部録音における verified_pcm 欠落の遮断 (PCM_PAYLOAD_MISSING)
    # =========================================================================
    def test_12_internal_recording_missing_verified_pcm(self):
        """内部録音で validator が verified_pcm を返さない場合、未検証ディスクフォールバックせず拒否すること"""
        wav_path = self._create_signed_wav(
            filename="20261103_100400-20261103_100405_TEST_77778888.wav",
            env="TEST",
        )

        mock_val = MagicMock()
        # permitted は True にするが verified_pcm は None
        mock_val.validate_in_memory.return_value = (
            ProvenanceStatus.VERIFIED_TEST,
            {"verified_pcm": None, "samplerate": 16000, "channels": 1},
        )
        mock_val.is_transmission_permitted.return_value = True

        res = self.processor.process_audio(
            wav_path,
            validator=mock_val,
            current_env="TEST",
            is_external=False,
        )
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("status"), "PCM_PAYLOAD_MISSING")
        self.assertIn("verified_pcm", res.get("detail", ""))
        self.assertIn("欠落", res.get("message", ""))
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 13. 不正な verified_pcm データの遮断 (INVALID_PCM_PAYLOAD)
    # =========================================================================
    def test_13_invalid_verified_pcm_rejected(self):
        """verified_pcm が bytes でない、空、またはサンプリングレート・チャンネル数不正の場合拒否すること"""
        wav_path = self._create_signed_wav()

        invalid_cases = [
            ("pcm_str", "not_bytes", 16000, 1),
            ("pcm_empty", b"", 16000, 1),
            ("bad_rate_zero", b"\x00\x00" * 100, 0, 1),
            ("bad_rate_neg", b"\x00\x00" * 100, -16000, 1),
            ("bad_rate_bool_true", b"\x00\x00" * 100, True, 1),
            ("bad_rate_bool_false", b"\x00\x00" * 100, False, 1),
            ("bad_channels_zero", b"\x00\x00" * 100, 16000, 0),
            ("bad_channels_three", b"\x00\x00" * 100, 16000, 3),
            ("bad_channels_bool_true", b"\x00\x00" * 100, 16000, True),
            ("bad_channels_bool_false", b"\x00\x00" * 100, 16000, False),
        ]

        for desc, pcm, rate, ch in invalid_cases:
            mock_val = MagicMock()
            mock_val.validate_in_memory.return_value = (
                ProvenanceStatus.VERIFIED_TEST,
                {"verified_pcm": pcm, "samplerate": rate, "channels": ch},
            )
            mock_val.is_transmission_permitted.return_value = True

            res = self.processor.process_audio(
                wav_path,
                validator=mock_val,
                current_env="TEST",
            )
            self.assertFalse(res.get("success"), f"{desc} では拒否されること")
            self.assertEqual(res.get("status"), "INVALID_PCM_PAYLOAD")
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 14. TOCTOU防止: メモリ上 verified_pcm の直接利用実証
    # =========================================================================
    def test_14_toctou_in_memory_pcm_used_directly(self):
        """ディスク上のファイルが改変・破壊されても、検証済みの verified_pcm が直接圧縮に使用されること"""
        wav_path = self._create_signed_wav()

        original_validate = self.validator.validate_in_memory

        def validate_and_tamper_disk(raw_bytes, *args, **kwargs):
            st, det = original_validate(raw_bytes, *args, **kwargs)
            # 検証完了直後、ディスク上のファイルを攻撃者想定で破壊
            with open(wav_path, "wb") as f:
                f.write(b"ATTACKER_OVERWRITTEN_CORRUPTED_GARBAGE")
            return st, det

        with patch.object(self.validator, "validate_in_memory", side_effect=validate_and_tamper_disk), \
             patch("opus_encoder.encode_pcm_to_opus_safe") as mock_encode_pcm:

            def mock_encode(pcm, rate, ch, out_path):
                with open(out_path, "wb") as f:
                    f.write(b"OGG_OPUS_MOCK_DATA")
                return len(b"OGG_OPUS_MOCK_DATA")

            mock_encode_pcm.side_effect = mock_encode

            res = self.processor.process_audio(
                wav_path,
                prompt_text="TOCTOU 検証",
                validator=self.validator,
                current_env="TEST",
            )

            self.assertTrue(res.get("success"), f"TOCTOU 耐性実証に失敗: {res.get('detail')}")
            # encode_pcm_to_opus_safe が呼ばれ、破壊されたディスクではなく改変前の検証済み PCM が渡されたこと
            mock_encode_pcm.assert_called_once()
            pcm_arg = mock_encode_pcm.call_args[0][0]
            self.assertEqual(len(pcm_arg), 16000)
            self.assertEqual(pcm_arg, b"\x00\x00" * 8000)

    # =========================================================================
    # 15. PRODUCTION環境における外部音声の拒否
    # =========================================================================
    def test_15_external_audio_in_production_rejected(self):
        """PRODUCTION環境では外部音声はいかなる形式・同意でも拒否されること"""
        ext_path = os.path.join(self.test_dir, "external_sample.mp3")
        with open(ext_path, "wb") as f:
            f.write(b"EXTERNAL_MP3_DATA")

        res = self.processor.process_audio(
            ext_path,
            validator=self.validator,
            current_env="PRODUCTION",
            is_external=True,
            user_consented=True,
        )
        self.assertFalse(res.get("success"))
        self.assertEqual(res.get("status"), "UNSIGNED_UNKNOWN")
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 16. TEST環境における外部非PCM音声の同意強制
    # =========================================================================
    def test_16_external_non_pcm_in_test_consent_enforcement(self):
        """TEST環境の外部非PCM音声は同意なしで拒否、同意ありで変換・圧縮処理に進むこと"""
        ext_path = os.path.join(self.test_dir, "external_audio.mp3")
        with open(ext_path, "wb") as f:
            f.write(b"EXTERNAL_VALID_MP3_DATA")

        # A. 同意なし (user_consented=False) -> 拒否
        res_no_consent = self.processor.process_audio(
            ext_path,
            validator=self.validator,
            current_env="TEST",
            is_external=True,
            user_consented=False,
        )
        self.assertFalse(res_no_consent.get("success"))
        self.assertEqual(res_no_consent.get("status"), "UNSIGNED_UNKNOWN")
        self.mock_client.client.models.generate_content.assert_not_called()

        # B. 同意あり (user_consented=True) -> 変換および圧縮が呼び出されること
        fake_conv_wav = self._create_signed_wav("temp_conv.wav")
        with patch.object(
            self.processor, "_convert_to_pcm_wav_if_needed", return_value=(fake_conv_wav, True)
        ) as mock_conv, \
             patch.object(self.processor, "_compress_to_opus", return_value="fake.ogg") as mock_comp, \
             patch("audio_processor.validate_audio_transmission_size", return_value=(True, "", 100)), \
             patch("os.path.getsize", return_value=100), \
             patch("builtins.open") as mock_open:

            mock_f = MagicMock()
            mock_f.read.return_value = b"FAKE_OPUS"
            mock_f.__enter__.return_value = mock_f
            mock_open.return_value = mock_f

            res_consent = self.processor.process_audio(
                ext_path,
                validator=self.validator,
                current_env="TEST",
                is_external=True,
                user_consented=True,
            )
            self.assertTrue(res_consent.get("success"))
            mock_conv.assert_called_once_with(ext_path, is_external=True)
            mock_comp.assert_called_once_with(fake_conv_wav)

    # =========================================================================
    # 17. Fail-Closed 共通保証: 原音保全・AI未呼出・戻り値スキーマ
    # =========================================================================
    def test_17_fail_closed_rejections_preserve_audio_and_never_call_ai(self):
        """遮断されたすべてのケースで source_retained=True, finish_reason=None, AI API未呼出が厳格に守られること"""
        wav_path = self._create_signed_wav()

        # 意図的に validator=None でテスト
        res = self.processor.process_audio(
            wav_path,
            validator=None,
            current_env="TEST",
        )
        self.assertFalse(res["success"])
        self.assertEqual(res["text"], "")
        self.assertIsNone(res["finish_reason"])
        self.assertTrue(res["source_retained"])
        self.assertIsInstance(res["message"], str)
        self.assertIsInstance(res["detail"], str)
        self.assertTrue(os.path.exists(wav_path))
        self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 18. FFmpeg不在時の外部非PCM音声遮断
    # =========================================================================
    def test_18_ffmpeg_missing_blocks_external_non_pcm(self):
        """FFmpeg が存在しない場合、外部非PCM音声の変換・送信を安全に拒否すること"""
        ext_path = os.path.join(self.test_dir, "external_audio.mp3")
        with open(ext_path, "wb") as f:
            f.write(b"EXTERNAL_MP3_DATA")

        with patch("shutil.which", return_value=None):
            res = self.processor.process_audio(
                ext_path,
                prompt_text="SOAP 指示",
                validator=self.validator,
                current_env="TEST",
                is_external=True,
                user_consented=True,
            )

            self.assertFalse(res["success"])
            self.assertEqual(res["message"], "送信処理エラー")
            self.assertIn("FFmpeg が必要ですが、システムに見つかりません", res["detail"])
            self.assertTrue(res["source_retained"])
            self.assertTrue(os.path.exists(ext_path))
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 19. FFmpeg起動失敗・変換失敗時の送信遮断
    # =========================================================================
    def test_19_ffmpeg_execution_failure_blocks_external_non_pcm(self):
        """FFmpeg の起動失敗・変換失敗時に送信を拒否し原音を保全すること"""
        import subprocess

        ext_path = os.path.join(self.test_dir, "corrupted_external.mp3")
        with open(ext_path, "wb") as f:
            f.write(b"CORRUPTED_MP3_DATA")

        with patch("shutil.which", return_value="C:\\dummy\\ffmpeg.exe"), \
             patch("subprocess.run", side_effect=subprocess.CalledProcessError(
                 returncode=1, cmd="ffmpeg", stderr="Corrupted input stream"
             )) as mock_subproc:

            res = self.processor.process_audio(
                ext_path,
                prompt_text="SOAP 指示",
                validator=self.validator,
                current_env="TEST",
                is_external=True,
                user_consented=True,
            )

            self.assertFalse(res["success"])
            self.assertEqual(res["message"], "送信処理エラー")
            self.assertIn("外部音声", res["detail"])
            self.assertIn("変換", res["detail"])
            self.assertTrue(res["source_retained"])
            self.assertTrue(os.path.exists(ext_path))
            self.mock_client.client.models.generate_content.assert_not_called()

    # =========================================================================
    # 20. FFmpeg不在でも内部録音を正常処理可能であること
    # =========================================================================
    def test_20_internal_recording_processed_without_ffmpeg(self):
        """内部録音は libopusenc によるインメモリ直接変換のため FFmpeg 不在でも処理可能であること"""
        wav_path = self._create_signed_wav()

        with patch("shutil.which", return_value=None), \
             patch("subprocess.run") as mock_subproc:

            res = self.processor.process_audio(
                wav_path,
                prompt_text="SOAP 指示",
                validator=self.validator,
                current_env="TEST",
                is_external=False,
            )

            self.assertTrue(res["success"])
            self.assertEqual(res["text"], "## SOAP 生成結果")
            mock_subproc.assert_not_called()
            self.mock_client.client.models.generate_content.assert_called_once()

    # =========================================================================
    # 21. FFmpeg不在でも外部16-bit PCM WAVを正常処理可能であること
    # =========================================================================
    def test_21_external_pcm_wav_processed_without_ffmpeg(self):
        """外部16-bit PCM WAV は出自検証器が verified_pcm を抽出するため FFmpeg 不在でも処理可能であること"""
        # 標準的な 16-bit PCM WAV (未署名外部ファイル)
        ext_wav_path = os.path.join(self.test_dir, "external_normal.wav")
        import wave
        with wave.open(ext_wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 8000)

        with patch("shutil.which", return_value=None), \
             patch("subprocess.run") as mock_subproc:

            res = self.processor.process_audio(
                ext_wav_path,
                prompt_text="SOAP 指示",
                validator=self.validator,
                current_env="TEST",
                is_external=True,
                user_consented=True,
            )

            self.assertTrue(res["success"])
            self.assertEqual(res["text"], "## SOAP 生成結果")
            mock_subproc.assert_not_called()
            self.mock_client.client.models.generate_content.assert_called_once()


if __name__ == "__main__":
    unittest.main()
