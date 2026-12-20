"""
tests/test_hardening_round6.py
Hardening Round 6 回帰テストスイート:
- audio_recorder.py (SetThreadExecutionState argtypes/restype、int16(-32768) VU 計算、stop_recording停止順序、joinタイムアウト検知、rename失敗時filename整合、削除リトライ)
- safe_wave_writer.py (sign_existing_wav_file v2署名＋AudioProvenanceValidator検証通過、未知env拒否、既存MESA上書き拒否、奇数バイトPCM拒否、repair fmt検証、4 GiB上限ガード)
- opus_encoder.py (日本語非ASCIIパス実測エンコード、DLLハンドル保持、空PCM拒否、drainエラー検知＆destroy後の削除順序確認、comments NULLチェック)
- size_validator.py (空データ日本語メッセージ)
- app_paths.py (frozen時MESA_RECORDS_DIR無視、ドライブ相対パス拒否)
- single_instance.py (acquire二重呼出の冪等性)
"""

from __future__ import annotations

import os
import shutil
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

import app_paths
import audio_recorder
import opus_encoder
import safe_wave_writer
import single_instance
import size_validator
from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
from safe_wave_writer import RecordingStatus, SafeWaveWriter


def _make_unsigned_wav(path: str, pcm: bytes, *, fmt_chunk_size: int = 16, channels: int = 1, samplerate: int = 16000) -> None:
    blockalign = channels * 2
    byterate = samplerate * blockalign
    hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        fmt_chunk_size,
        1,
        channels,
        samplerate,
        byterate,
        blockalign,
        16,
        b"data",
        len(pcm),
    )
    Path(path).write_bytes(hdr + pcm)


class TestAudioRecorderHardeningRound6(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r6_rec_")

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel32 only")
    def test_set_thread_execution_state_argtypes_configured(self) -> None:
        self.assertIsNotNone(audio_recorder._k32.SetThreadExecutionState.argtypes)
        self.assertIsNotNone(audio_recorder._k32.SetThreadExecutionState.restype)

    def test_callback_handles_int16_min_without_overflow(self) -> None:
        rec = audio_recorder.AudioRecorder(self.temp_dir)
        block = np.array([[-32768], [-32768]], dtype=np.int16)
        rec._callback(block, 2, None, None)
        self.assertEqual(rec.current_volume, 1.0)
        self.assertEqual(rec.vu_queue.get_nowait(), 1.0)

    def test_stop_recording_order_rename_failure_and_join_timeout(self) -> None:
        events: list[str] = []
        rec = audio_recorder.AudioRecorder(self.temp_dir)
        rec.is_recording = True
        rec.env = "TEST"
        rec.filepath = os.path.join(self.temp_dir, "temp_recording_TEST_abc12345.wav")
        _make_unsigned_wav(rec.filepath, b"\x00\x00" * 1600)

        class _FakeStream:
            def stop(self):
                events.append(f"stream_stop:is_rec={rec.is_recording}:status={rec._target_status}")

            def close(self):
                events.append("stream_close")

        class _FakeThread:
            def __init__(self, alive: bool = False):
                self._alive = alive

            def join(self, timeout=None):
                events.append(f"join:is_rec={rec.is_recording}:status={int(rec._target_status)}")

            def is_alive(self):
                return self._alive

        rec._stream = _FakeStream()
        rec._writer_thread = _FakeThread(alive=False)
        with patch("audio_recorder.os.rename", side_effect=OSError("locked")), patch(
            "audio_recorder._prevent_sleep"
        ):
            res = rec.stop_recording(status=RecordingStatus.COMPLETED)

        self.assertEqual(events[0], "stream_stop:is_rec=True:status=0")
        self.assertEqual(events[1], "stream_close")
        self.assertEqual(events[2], f"join:is_rec=False:status={int(RecordingStatus.COMPLETED)}")
        self.assertEqual(res["filename"], os.path.basename(res["filepath"]))
        self.assertEqual(res["filename"], "temp_recording_TEST_abc12345.wav")

        # Writer still alive after join -> raises RuntimeError
        rec2 = audio_recorder.AudioRecorder(self.temp_dir)
        rec2.is_recording = True
        rec2.filepath = os.path.join(self.temp_dir, "temp_recording_TEST_stuck.wav")
        _make_unsigned_wav(rec2.filepath, b"\x00\x00" * 100)
        rec2._writer_thread = _FakeThread(alive=True)
        with patch("audio_recorder._prevent_sleep"), self.assertRaises(RuntimeError):
            rec2.stop_recording(status=RecordingStatus.COMPLETED)

    def test_remove_file_with_retry_recovers_transient_lock(self) -> None:
        target = os.path.join(self.temp_dir, "temp.meta")
        Path(target).write_text("meta", encoding="utf-8")
        real_remove = os.remove
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("busy")
            return real_remove(path)

        with patch("audio_recorder.os.remove", side_effect=flaky), patch("audio_recorder.time.sleep"):
            self.assertTrue(audio_recorder._remove_file_with_retry(target))
        self.assertEqual(calls["n"], 3)
        self.assertFalse(os.path.exists(target))


class TestSafeWaveWriterHardeningRound6(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="mesa_r6_sww_")
        self.key = b"\x55" * 32
        self.key_id = b"\x66" * 8
        self.key_info = {"hmac_key": self.key, "key_id": self.key_id}
        self.validator = AudioProvenanceValidator(self.key, self.key_id)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_sign_existing_wav_file_v2_passes_provenance_validator(self) -> None:
        wav_path = os.path.join(self.temp_dir, "recover_prod.wav")
        _make_unsigned_wav(wav_path, b"\x01\x00" * 800)

        ok = SafeWaveWriter.sign_existing_wav_file(wav_path, env="PRODUCTION", key_info=self.key_info)
        self.assertTrue(ok)

        raw = Path(wav_path).read_bytes()
        status, details = self.validator.validate_in_memory(raw, filename="recover_prod.wav")
        self.assertEqual(status, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(details["mesa_version"], 2)
        self.assertEqual(details["recording_status"], RecordingStatus.INTERRUPTED)

        # Re-signing an already signed WAV must be rejected
        self.assertFalse(SafeWaveWriter.sign_existing_wav_file(wav_path, env="PRODUCTION", key_info=self.key_info))

    def test_sign_existing_wav_rejects_bad_env_and_odd_pcm_and_repair_checks_fmt(self) -> None:
        wav_path = os.path.join(self.temp_dir, "bad_env.wav")
        _make_unsigned_wav(wav_path, b"\x00\x00" * 100)
        self.assertFalse(SafeWaveWriter.sign_existing_wav_file(wav_path, env="STAGING", key_info=self.key_info))
        self.assertFalse(SafeWaveWriter.sign_existing_wav_file(wav_path, env="", key_info=self.key_info))

        odd_path = os.path.join(self.temp_dir, "odd_pcm.wav")
        _make_unsigned_wav(odd_path, b"\x00\x00\x00")
        self.assertFalse(SafeWaveWriter.sign_existing_wav_file(odd_path, env="TEST", key_info=self.key_info))

        bad_fmt = os.path.join(self.temp_dir, "bad_fmt.wav")
        _make_unsigned_wav(bad_fmt, b"\x00\x00" * 100, fmt_chunk_size=18)
        self.assertFalse(SafeWaveWriter.repair_wav_header(bad_fmt))

    def test_write_frames_guards_4gib_limit(self) -> None:
        wav_path = os.path.join(self.temp_dir, "limit.wav")
        w = SafeWaveWriter(wav_path)
        try:
            w.bytes_written = 0xFFFFFFFF - 10
            with self.assertRaises(OverflowError):
                w.write_frames(b"\x00\x00" * 100)
        finally:
            w.bytes_written = 0
            w.close()


class TestOpusEncoderHardeningRound6(unittest.TestCase):
    def setUp(self) -> None:
        self.jp_dir = tempfile.mkdtemp(prefix="日本語テスト_診療_")

    def tearDown(self) -> None:
        shutil.rmtree(self.jp_dir, ignore_errors=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows DLL dir handle only")
    def test_dll_dir_handle_retained_and_non_ascii_japanese_path_encodes(self) -> None:
        if opus_encoder.DLL_DIR:
            self.assertIsNotNone(opus_encoder._DLL_DIR_HANDLE)
        out_path = os.path.join(self.jp_dir, "音声出力.ogg")
        size = opus_encoder.encode_pcm_to_opus_safe(b"\x00\x00" * 1600, 16000, 1, out_path)
        self.assertGreater(size, 0)
        self.assertTrue(os.path.isfile(out_path))

    def test_empty_pcm_and_null_comments_rejected(self) -> None:
        out_path = os.path.join(self.jp_dir, "empty.ogg")
        with self.assertRaises(ValueError):
            opus_encoder.encode_pcm_to_opus_safe(b"", 16000, 1, out_path)

        with patch.object(opus_encoder.libopusenc, "ope_comments_create", return_value=None):
            with self.assertRaises(RuntimeError):
                opus_encoder.encode_pcm_to_opus_safe(b"\x00\x00" * 160, 16000, 1, out_path)

    def test_drain_error_destroys_encoder_before_removing_output(self) -> None:
        out_path = os.path.join(self.jp_dir, "drain_fail.ogg")
        Path(out_path).write_bytes(b"partial")
        order: list[str] = []
        real_remove = os.remove

        def track_destroy(enc):
            order.append("destroy")

        def track_remove(path):
            order.append("remove")
            return real_remove(path)

        with (
            patch.object(opus_encoder.libopusenc, "ope_comments_create", return_value=object()),
            patch.object(opus_encoder.libopusenc, "ope_comments_add", return_value=0),
            patch.object(opus_encoder.libopusenc, "ope_comments_destroy"),
            patch.object(opus_encoder.libopusenc, "ope_encoder_create_file", return_value=object()),
            patch.object(opus_encoder.libopusenc, "ope_encoder_write", return_value=0),
            patch.object(opus_encoder.libopusenc, "ope_encoder_drain", return_value=-1),
            patch.object(opus_encoder.libopusenc, "ope_encoder_destroy", side_effect=track_destroy),
            patch("opus_encoder.os.remove", side_effect=track_remove),
        ):
            with self.assertRaises(RuntimeError):
                opus_encoder.encode_pcm_to_opus_safe(b"\x00\x00" * 160, 16000, 1, out_path)

        self.assertEqual(order, ["destroy", "remove"])
        self.assertFalse(os.path.exists(out_path))


class TestSmallCoreModulesHardeningRound6(unittest.TestCase):
    def test_size_validator_empty_audio_japanese_message(self) -> None:
        ok, msg, est = size_validator.validate_audio_transmission_size(0)
        self.assertFalse(ok)
        self.assertEqual(est, 0)
        self.assertIn("音声データが空です", msg)

    def test_app_paths_frozen_ignores_records_env_and_blocks_drive_paths(self) -> None:
        tmp = tempfile.mkdtemp(prefix="mesa_r6_paths_")
        try:
            with (
                patch.object(sys, "frozen", True, create=True),
                patch.dict(os.environ, {"MESA_RECORDS_DIR": tmp, "LOCALAPPDATA": tmp}),
            ):
                resolved = app_paths.get_records_dir()
            self.assertNotEqual(resolved.resolve(), Path(tmp).resolve())
            self.assertEqual(resolved.name, "records")

            self.assertIsNone(app_paths.get_distribution_doc_path("C:relative.txt"))
            self.assertIsNone(app_paths.get_distribution_doc_path(r"D:\abs.txt"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows mutex only")
    def test_single_instance_acquire_is_idempotent(self) -> None:
        locker = single_instance.SingleInstanceLocker(app_id="MeSA_Test_R6_Idempotent_Mutex")
        try:
            ok1, reason1 = locker.acquire()
            self.assertTrue(ok1)
            self.assertEqual(reason1, "OK")
            handle1 = locker.mutex

            with patch.object(single_instance.kernel32, "CreateMutexW") as mock_create:
                ok2, reason2 = locker.acquire()
            mock_create.assert_not_called()
            self.assertTrue(ok2)
            self.assertEqual(reason2, "OK")
            self.assertEqual(locker.mutex, handle1)
            self.assertTrue(locker.is_locked)
        finally:
            locker.release()


if __name__ == "__main__":
    unittest.main()
