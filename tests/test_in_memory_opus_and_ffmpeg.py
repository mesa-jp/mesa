"""Step 1B: 完全オンメモリ Ogg Opus エンコード & FFmpeg パイプ化の単体テスト。

検証対象:
1. `opus_encoder.encode_pcm_to_opus_bytes()` の完全オンメモリ動作（32 kbps + OPUS_APPLICATION_VOIP）
2. コールバック 3 点ガード（生存保証・例外遮断・出力サイズ上限超過時の即停止）
3. `AudioProcessor` 実行時に `Temp/` へ一時ファイル（`.ogg` / `.wav`）が 1 バイトも生成されないこと
4. FFmpeg `pipe:1` のサイズ上限・タイムアウト・異常時の確実なプロセス強制終了 (`kill` + `wait`)
5. 成功時およびエラー時の `finally` における平文 PCM バッファのゼロ埋め解放
"""

from __future__ import annotations

import io
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

import app_paths
from audio_processor import (
    AudioConversionError,
    AudioProcessor,
    AudioSizeExceededError,
)
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
import opus_encoder
from opus_encoder import (
    DEFAULT_OPUS_BITRATE,
    OPUS_APPLICATION_VOIP,
    OpusOutputSizeExceededError,
    encode_pcm_to_opus_bytes,
)


def _make_speech_like_pcm(seconds: float, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """音声帯域の複合正弦波 16-bit PCM を生成する。"""
    n_frames = int(round(seconds * sample_rate))
    buf = bytearray(n_frames * channels * 2)
    pos = 0
    for i in range(n_frames):
        t = i / float(sample_rate)
        # 220Hz + 660Hz + 1320Hz + 簡易エンベロープ
        env = 0.5 + 0.5 * math.sin(2.0 * math.pi * 3.0 * t)
        val = int(
            14000.0
            * env
            * (
                0.55 * math.sin(2.0 * math.pi * 220.0 * t)
                + 0.30 * math.sin(2.0 * math.pi * 660.0 * t)
                + 0.15 * math.sin(2.0 * math.pi * 1320.0 * t)
            )
        )
        val = max(-32767, min(32767, val))
        sample = struct.pack("<h", val)
        for _ in range(channels):
            buf[pos:pos + 2] = sample
            pos += 2
    return bytes(buf)


def _make_wav_file(path: str, pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> None:
    with wave.open(path, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)


class TestInMemoryOpusEncoder(unittest.TestCase):
    def test_encode_pcm_to_opus_bytes_32kbps_voip_and_valid_headers(self) -> None:
        pcm_10s = _make_speech_like_pcm(10.0, sample_rate=16000, channels=1)
        opus_bytes = encode_pcm_to_opus_bytes(pcm_10s, 16000, 1)

        self.assertIsInstance(opus_bytes, bytes)
        self.assertEqual(opus_bytes[:4], b"OggS")
        self.assertIn(b"OpusHead", opus_bytes[:128])
        self.assertIn(b"OpusTags", opus_bytes[:256])

        # 32 kbps VOIP 設定で 10 秒音声は概ね 30KB〜55KB 程度（WAV 320KB に対し 1/6〜1/10 に圧縮）
        self.assertGreater(len(opus_bytes), 5_000)
        self.assertLess(len(opus_bytes), 65_000)
        self.assertEqual(DEFAULT_OPUS_BITRATE, 32000)
        self.assertEqual(OPUS_APPLICATION_VOIP, 2048)

    def test_accepts_bytearray_and_memoryview_and_stereo_48khz(self) -> None:
        pcm = bytearray(_make_speech_like_pcm(2.0, sample_rate=48000, channels=2))
        out_ba = encode_pcm_to_opus_bytes(pcm, 48000, 2)
        out_mv = encode_pcm_to_opus_bytes(memoryview(pcm), 48000, 2)
        self.assertEqual(out_ba[:4], b"OggS")
        self.assertEqual(out_mv[:4], b"OggS")
        self.assertIn(b"OpusHead", out_ba[:128])
        self.assertIn(b"OpusHead", out_mv[:128])
        # libopusenc はストリーム毎にランダムな Ogg シリアル番号を振るため長さ・チャネル数で一致検証
        self.assertEqual(len(out_ba), len(out_mv))
        ch_offset = out_ba.index(b"OpusHead") + 9
        self.assertEqual(out_ba[ch_offset], 2)
        self.assertEqual(out_mv[ch_offset], 2)

    def test_max_output_bytes_guard_stops_encoding_cleanly(self) -> None:
        pcm_10s = _make_speech_like_pcm(10.0, sample_rate=16000, channels=1)
        with self.assertRaises(OpusOutputSizeExceededError):
            encode_pcm_to_opus_bytes(pcm_10s, 16000, 1, max_output_bytes=512)

    def test_callback_exception_is_contained_without_crashing_c_boundary(self) -> None:
        pcm_2s = _make_speech_like_pcm(2.0, sample_rate=16000, channels=1)
        with patch("opus_encoder.ctypes.string_at", side_effect=RuntimeError("simulated callback boom")):
            with self.assertRaises(RuntimeError) as ctx:
                encode_pcm_to_opus_bytes(pcm_2s, 16000, 1)
        self.assertIn("simulated callback boom", str(ctx.exception))

    def test_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"", 16000, 1)
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"\x00\x00\x00", 16000, 1)  # 奇数バイト
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"\x00\x00" * 100, 11025, 1)  # 非対応レート
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"\x00\x00" * 100, 16000, 3)  # 非対応 ch
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"\x00\x00" * 100, 16000, 1, bitrate=100)
        with self.assertRaises(ValueError):
            encode_pcm_to_opus_bytes(b"\x00\x00" * 100, 16000, 1, max_output_bytes=0)


class TestAudioProcessorZeroTempFilesAndFfmpegPipe(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = tempfile.TemporaryDirectory()
        self.root_path = Path(self.tmp_root.name)
        self.temp_dir = self.root_path / "temp"
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.records_dir = self.root_path / "records"
        self.records_dir.mkdir(parents=True, exist_ok=True)

        self._orig_override = app_paths._OVERRIDE_APP_DATA_ROOT
        app_paths._OVERRIDE_APP_DATA_ROOT = self.root_path

        self.mock_client = MagicMock()
        self.mock_client.profile.model = "gemini-3.8-flash"
        mock_resp = MagicMock()
        mock_resp.text = "S) テスト\nO) 特記なし\nA) 評価\nP) 方針"
        mock_cand = MagicMock()
        mock_cand.finish_reason = "STOP"
        mock_resp.candidates = [mock_cand]
        self.mock_client.client.models.generate_content.return_value = mock_resp

        self.processor = AudioProcessor(self.mock_client)

    def tearDown(self) -> None:
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        self.tmp_root.cleanup()

    def test_process_audio_creates_zero_temp_files_and_zeros_bytearray_pcm(self) -> None:
        """実 libopusenc オンメモリ変換を通して Temp/ に 1 ファイルも作成されないことを実証する。"""
        wav_path = str(self.records_dir / "rec_20261229_100000_TEST_0001.wav")
        pcm = _make_speech_like_pcm(2.0, sample_rate=16000, channels=1)
        _make_wav_file(wav_path, pcm)

        # verified_pcm を bytearray として返す validator（Step 1C .mesaenc 復号と同等）
        mutable_pcm = bytearray(pcm)
        validator = MagicMock()
        validator.validate_in_memory.return_value = (
            ProvenanceStatus.VERIFIED_TEST,
            {
                "verified_pcm": mutable_pcm,
                "samplerate": 16000,
                "channels": 1,
            },
        )
        validator.is_transmission_permitted.return_value = True

        # get_app_temp_dir が一度も呼ばれないことも監視
        with patch("audio_processor.get_app_temp_dir", side_effect=AssertionError("Temp dir must not be used")):
            res = self.processor.process_audio(
                wav_path,
                prompt_text="SOAP",
                validator=validator,
                current_env="TEST",
            )

        self.assertTrue(res["success"], f"Unexpected failure: {res}")
        self.assertEqual(os.listdir(self.temp_dir), [])
        # finally で平文 PCM バッファがゼロ埋めクリアされていること
        self.assertEqual(len(mutable_pcm), 0)

        # Gemini 側へ渡された音声バイト列が有効な Ogg Opus であること
        contents = self.mock_client.client.models.generate_content.call_args[1]["contents"]
        audio_part = contents[-1]
        self.assertEqual(audio_part.inline_data.mime_type, "audio/ogg")
        self.assertEqual(audio_part.inline_data.data[:4], b"OggS")
        self.assertIn(b"OpusHead", audio_part.inline_data.data[:128])

    def test_zero_fill_runs_even_on_api_error(self) -> None:
        wav_path = str(self.records_dir / "rec_20261229_100001_TEST_0002.wav")
        pcm = _make_speech_like_pcm(1.0, sample_rate=16000, channels=1)
        _make_wav_file(wav_path, pcm)

        mutable_pcm = bytearray(pcm)
        validator = MagicMock()
        validator.validate_in_memory.return_value = (
            ProvenanceStatus.VERIFIED_TEST,
            {"verified_pcm": mutable_pcm, "samplerate": 16000, "channels": 1},
        )
        validator.is_transmission_permitted.return_value = True

        self.mock_client.client.models.generate_content.side_effect = RuntimeError("network boom")
        res = self.processor.process_audio(
            wav_path,
            prompt_text="SOAP",
            validator=validator,
            current_env="TEST",
        )
        self.assertFalse(res["success"])
        self.assertEqual(len(mutable_pcm), 0)
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_external_non_pcm_ffmpeg_pipe_creates_zero_temp_files(self) -> None:
        """外部非 PCM 音声 (MP3/M4A 等) の FFmpeg 変換が pipe:1 で完結し Temp/ に一切書かないこと。"""
        ext_path = str(self.root_path / "external_sample.m4a")
        with open(ext_path, "wb") as fh:
            fh.write(b"NOT_A_WAV_M4A_BYTES")

        pcm_2s = _make_speech_like_pcm(2.0, sample_rate=16000, channels=1)

        # 実サブプロセス (Python) で pipe:1 へ PCM を書き出すフェイク ffmpeg を実行
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            # コマンド引数契約の検証
            self.assertIn("-nostdin", cmd)
            self.assertIn("s16le", cmd)
            self.assertIn("pipe:1", cmd)
            self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)
            script = (
                "import sys; "
                f"sys.stdout.buffer.write(b'\\x00\\x01' * {len(pcm_2s) // 2}); "
                "sys.stdout.buffer.flush()"
            )
            return real_popen([sys.executable, "-c", script], **kwargs)

        with patch("audio_processor.shutil.which", return_value="ffmpeg"), \
             patch("audio_processor.subprocess.Popen", side_effect=fake_popen):
            res = self.processor.process_audio(
                ext_path,
                prompt_text="SOAP",
                is_external=True,
                validator=AudioProvenanceValidator(),
                user_consented=True,
                current_env="TEST",
            )

        self.assertTrue(res["success"], f"Unexpected failure: {res}")
        self.assertEqual(os.listdir(self.temp_dir), [])
        contents = self.mock_client.client.models.generate_content.call_args[1]["contents"]
        self.assertEqual(contents[-1].inline_data.data[:4], b"OggS")

    def test_ffmpeg_pipe_enforces_max_pcm_bytes_and_kills_process(self) -> None:
        """FFmpeg が上限超の PCM を出力し続ける場合、即 kill して AudioSizeExceededError を送出すること。"""
        ext_path = str(self.root_path / "oversize.mp3")
        with open(ext_path, "wb") as fh:
            fh.write(b"FAKE_MP3")

        real_popen = subprocess.Popen
        spawned_procs: list[subprocess.Popen] = []

        def fake_infinite_popen(cmd, **kwargs):
            # 無限に PCM を吐き出す暴走プロセスを模擬
            script = (
                "import sys\n"
                "chunk = b'\\x01\\x02' * 32768\n"
                "while True:\n"
                "    try:\n"
                "        sys.stdout.buffer.write(chunk)\n"
                "        sys.stdout.buffer.flush()\n"
                "    except BrokenPipeError:\n"
                "        break\n"
            )
            p = real_popen([sys.executable, "-c", script], **kwargs)
            spawned_procs.append(p)
            return p

        with patch("audio_processor.shutil.which", return_value="ffmpeg"), \
             patch("audio_processor.subprocess.Popen", side_effect=fake_infinite_popen):
            with self.assertRaises(AudioSizeExceededError):
                self.processor._decode_external_to_pcm_in_memory(
                    ext_path,
                    is_external=True,
                    max_pcm_bytes=128 * 1024,  # 128 KiB 上限で即遮断
                    timeout_sec=10.0,
                )

        self.assertEqual(len(spawned_procs), 1)
        # プロセスが確実に終了・回収されていること
        self.assertIsNotNone(spawned_procs[0].poll())
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_ffmpeg_pipe_enforces_timeout_and_kills_hung_process(self) -> None:
        """FFmpeg がハングした場合、timeout_sec で確実に kill し AudioConversionError を送出すること。"""
        ext_path = str(self.root_path / "hung.mp3")
        with open(ext_path, "wb") as fh:
            fh.write(b"FAKE_MP3")

        real_popen = subprocess.Popen
        spawned_procs: list[subprocess.Popen] = []

        def fake_hung_popen(cmd, **kwargs):
            p = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            spawned_procs.append(p)
            return p

        with patch("audio_processor.shutil.which", return_value="ffmpeg"), \
             patch("audio_processor.subprocess.Popen", side_effect=fake_hung_popen):
            with self.assertRaises(AudioConversionError) as ctx:
                self.processor._decode_external_to_pcm_in_memory(
                    ext_path,
                    is_external=True,
                    timeout_sec=0.4,
                )

        self.assertIn("タイムアウト", str(ctx.exception))
        self.assertEqual(len(spawned_procs), 1)
        self.assertIsNotNone(spawned_procs[0].poll())
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_opus_output_size_exceeded_maps_to_size_exceeded_error_code(self) -> None:
        """encode_pcm_to_opus_bytes の上限超過が SIZE_EXCEEDED へ正規マップされること。"""
        wav_path = str(self.records_dir / "rec_20261229_100002_TEST_0003.wav")
        pcm = _make_speech_like_pcm(1.0)
        _make_wav_file(wav_path, pcm)

        validator = MagicMock()
        validator.validate_in_memory.return_value = (
            ProvenanceStatus.VERIFIED_TEST,
            {"verified_pcm": bytearray(pcm), "samplerate": 16000, "channels": 1},
        )
        validator.is_transmission_permitted.return_value = True

        with patch(
            "audio_processor.encode_pcm_to_opus_bytes",
            side_effect=OpusOutputSizeExceededError("output cap exceeded"),
        ):
            res = self.processor.process_audio(
                wav_path,
                prompt_text="SOAP",
                validator=validator,
                current_env="TEST",
            )

        self.assertFalse(res["success"])
        self.assertEqual(res["error_code"], "SIZE_EXCEEDED")
        self.assertTrue(res["source_retained"])


if __name__ == "__main__":
    unittest.main()
