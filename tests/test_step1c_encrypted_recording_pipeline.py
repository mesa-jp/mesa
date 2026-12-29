"""Step 1C: オンザフライ暗号化録音 (.mesaenc)・Provenance 統合・オンメモリ 5 秒マイクテストの単体・結合テスト。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

import app_paths
from audio_processor import AudioProcessor
from audio_provenance_validator import (
    AudioProvenanceValidator,
    ProvenanceStatus,
    RecordingStatus,
)
from audio_recorder import AudioRecorder
from config_manager import ConfigManager
from encrypted_audio_container import (
    ContainerStatus,
    EncryptedAudioWriter,
    MESAENC_HEADER_SIZE,
    decrypt_and_verify_mesaenc_file,
    recover_crashed_mesaenc_file,
)
import mic_dialog_ctk
from recording_key_store import ENV_PROD, ENV_TEST, InMemoryDekStore


class _SyntheticInputStream:
    """PortAudio コールバックを別スレッドで模倣する合成 16kHz PCM ストリーム。"""

    def __init__(self, samplerate=16000, channels=1, dtype="int16", device=None, callback=None, **_kwargs):
        self.samplerate = samplerate
        self.channels = channels
        self.callback = callback
        self.active = False
        self.callback_thread_id: int | None = None
        self._thread: threading.Thread | None = None

    def start(self):
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        self.callback_thread_id = threading.get_ident()
        chunk_frames = max(1, int(self.samplerate * 0.05))  # 50ms
        block = np.full((chunk_frames, self.channels), 1024, dtype=np.int16)
        while self.active:
            if self.callback:
                try:
                    self.callback(block, chunk_frames, None, None)
                except Exception:
                    pass
            time.sleep(0.02)

    def stop(self):
        self.active = False
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

    def close(self):
        self.stop()


class TestEncryptedAudioRecorderAndValidator(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = tempfile.TemporaryDirectory()
        self.root_path = Path(self.tmp_root.name)
        self.records_dir = self.root_path / "records"
        self.temp_dir = self.root_path / "temp"
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)

        self._orig_override = app_paths._OVERRIDE_APP_DATA_ROOT
        app_paths._OVERRIDE_APP_DATA_ROOT = self.root_path

        self.key_store = InMemoryDekStore()
        self.streams: list[_SyntheticInputStream] = []

        def make_stream(*args, **kwargs):
            s = _SyntheticInputStream(*args, **kwargs)
            self.streams.append(s)
            return s

        self._p_check = patch("audio_recorder.sd.check_input_settings", return_value=None)
        self._p_stream = patch("audio_recorder.sd.InputStream", side_effect=make_stream)
        self._p_check.start()
        self._p_stream.start()

    def tearDown(self) -> None:
        self._p_stream.stop()
        self._p_check.stop()
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        self.tmp_root.cleanup()

    def test_on_the_fly_mesaenc_recording_creates_zero_wav_or_meta_and_runs_in_writer_thread(self) -> None:
        """録音開始〜終了まで .wav / .meta を一切作らず、暗号化がコールバック外スレッドで実行されること。"""
        writer_thread_ids: list[int] = []
        orig_write_pcm = EncryptedAudioWriter.write_pcm

        def spy_write_pcm(writer_self, pcm_bytes):
            writer_thread_ids.append(threading.get_ident())
            return orig_write_pcm(writer_self, pcm_bytes)

        recorder = AudioRecorder(
            output_dir=str(self.records_dir),
            sample_rate=16000,
            channels=1,
            key_store=self.key_store,
            chunk_seconds=0.2,  # テスト用に 0.2 秒チャンクで複数フレーム発火を確認
        )
        self.assertTrue(recorder.uses_encrypted_container)

        with patch.object(EncryptedAudioWriter, "write_pcm", new=spy_write_pcm):
            self.assertTrue(recorder.start_recording(env="PRODUCTION"))
            self.assertIsNotNone(recorder.active_rec_id)
            self.assertEqual(recorder.active_rec_id, recorder.rec_id)
            time.sleep(0.35)
            # 録音中も .wav / .meta は一切存在しないこと
            mid_files = os.listdir(self.records_dir)
            self.assertTrue(all(f.endswith(".mesaenc") for f in mid_files), f"Unexpected files: {mid_files}")

            res = recorder.stop_recording(status=RecordingStatus.COMPLETED)

        self.assertIsNone(recorder.active_rec_id)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertTrue(res["encrypted"])
        self.assertTrue(res["filename"].endswith(".mesaenc"))
        self.assertIn("_PROD_", res["filename"])
        self.assertEqual(res["status"], RecordingStatus.COMPLETED)

        # 暗号化書込みが PortAudio コールバックスレッドとは別スレッドで実行されたこと（音飛び防止）
        self.assertGreater(len(writer_thread_ids), 0)
        cb_tid = self.streams[-1].callback_thread_id
        self.assertIsNotNone(cb_tid)
        self.assertTrue(all(tid != cb_tid for tid in writer_thread_ids))

        # ディレクトリに .wav / .meta が一切残らないこと
        final_files = os.listdir(self.records_dir)
        self.assertEqual(final_files, [res["filename"]])

        # AudioProvenanceValidator による復号・出自検証
        validator = AudioProvenanceValidator(key_store=self.key_store)
        with open(res["filepath"], "rb") as fh:
            raw = fh.read()
        prov_st, det = validator.validate_in_memory(raw, filename=res["filename"])
        self.assertEqual(prov_st, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(det["format"], "mesaenc")
        self.assertEqual(det["recording_status"], RecordingStatus.COMPLETED)
        self.assertFalse(det["is_interrupted"])
        self.assertFalse(det["is_crash_recovered"])
        self.assertIsInstance(det["verified_pcm"], bytearray)
        self.assertGreater(len(det["verified_pcm"]), 0)

    def test_distinction_between_live_interrupted_and_crash_recovered(self) -> None:
        """生存中異常停止 (is_interrupted=True) とクラッシュ復旧 (is_crash_recovered=True) が明確に分離されること。"""
        validator = AudioProvenanceValidator(key_store=self.key_store)

        # 1. 生存中の異常停止（マイク切断・入力オーバーフロー）
        rec1 = AudioRecorder(
            output_dir=str(self.records_dir),
            key_store=self.key_store,
            chunk_seconds=0.2,
        )
        rec1.start_recording(env="PRODUCTION")
        time.sleep(0.25)
        rec1.input_overflow_detected = True  # COMPLETED 指定でも INTERRUPTED へ自動フォールバック
        res1 = rec1.stop_recording(status=RecordingStatus.COMPLETED)
        assert res1 is not None
        self.assertEqual(res1["status"], RecordingStatus.INTERRUPTED)

        with open(res1["filepath"], "rb") as fh:
            st1, det1 = validator.validate_in_memory(fh.read(), filename=res1["filename"])
        self.assertEqual(st1, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(det1["recording_status"], RecordingStatus.INTERRUPTED)
        self.assertTrue(det1["is_interrupted"])
        self.assertFalse(det1["is_crash_recovered"])
        self.assertEqual(det1["container_status"], ContainerStatus.VALID_INTERRUPTED.value)

        # 2. 電源断・強制終了相当（is_final=1 欠落＋末尾半端バイト）
        rec2 = AudioRecorder(
            output_dir=str(self.records_dir),
            key_store=self.key_store,
            chunk_seconds=0.2,
        )
        rec2.start_recording(env="PRODUCTION")
        time.sleep(0.5)
        res2 = rec2.stop_recording(status=RecordingStatus.COMPLETED)
        assert res2 is not None

        # 最終フレームを途中切断してクラッシュ状態を模擬
        with open(res2["filepath"], "rb") as fh:
            full_bytes = fh.read()
        dec_full = decrypt_and_verify_mesaenc_file(res2["filepath"], self.key_store)
        self.assertGreaterEqual(dec_full.frame_count, 2)
        crashed_path = str(self.records_dir / "temp_recording_PROD_crashed.mesaenc")
        with open(crashed_path, "wb") as fh:
            fh.write(full_bytes[:-10])  # 最終フレームのタグ途中で切断

        # 復旧前（末尾半端バイトあり）: Fail-Closed で未復旧拒否
        with open(crashed_path, "rb") as fh:
            st_unrec, det_unrec = validator.validate_in_memory(fh.read(), filename=os.path.basename(crashed_path))
        self.assertEqual(st_unrec, ProvenanceStatus.INVALID_WAV)
        self.assertTrue(det_unrec.get("is_crash_recovered"))
        self.assertGreater(det_unrec.get("truncated_tail_bytes", 0), 0)

        # 起動時復旧スキャン相当 (recover_crashed_mesaenc_file) 実行後
        info = recover_crashed_mesaenc_file(crashed_path, self.key_store)
        self.assertEqual(info.status, ContainerStatus.INCOMPLETE_CRASH)
        self.assertEqual(info.truncated_tail_bytes, 0)

        with open(crashed_path, "rb") as fh:
            st2, det2 = validator.validate_in_memory(fh.read(), filename=os.path.basename(crashed_path))
        self.assertEqual(st2, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(det2["recording_status"], RecordingStatus.INTERRUPTED)
        self.assertFalse(det2["is_interrupted"])      # 生存中異常停止とは区別される
        self.assertTrue(det2["is_crash_recovered"])   # クラッシュ復旧フラグのみ True
        self.assertEqual(det2["container_status"], ContainerStatus.INCOMPLETE_CRASH.value)

    def test_cancel_and_stream_failure_clean_up_file_and_dek(self) -> None:
        recorder = AudioRecorder(
            output_dir=str(self.records_dir),
            key_store=self.key_store,
            chunk_seconds=0.2,
        )
        recorder.start_recording(env="PRODUCTION")
        rec_id = recorder.rec_id
        temp_path = recorder.filepath
        self.assertIsNotNone(rec_id)
        assert rec_id is not None and temp_path is not None
        self.assertIsNotNone(self.key_store.get_key(rec_id))
        time.sleep(0.15)

        recorder.cancel_recording()
        self.assertFalse(os.path.exists(temp_path))
        self.assertIsNone(self.key_store.get_key(rec_id))
        self.assertIsNone(recorder.active_rec_id)

        # ストリーム開始失敗時も部分ファイルと DEK がロールバック削除されること
        with patch("audio_recorder.sd.InputStream", side_effect=RuntimeError("mic open failed")):
            with self.assertRaises(RuntimeError):
                recorder.start_recording(env="PRODUCTION")
        self.assertEqual(self.key_store.list_key_ids(), [])
        self.assertEqual(os.listdir(self.records_dir), [])

    def test_end_to_end_mesaenc_send_zero_temp_files_and_prod_isolation(self) -> None:
        """録音(.mesaenc) -> AudioProcessor 送信で Temp/ 0 ファイル・PROD->TEST 外部すり替え遮断を検証。"""
        recorder = AudioRecorder(
            output_dir=str(self.records_dir),
            key_store=self.key_store,
            chunk_seconds=0.2,
        )
        recorder.start_recording(env="PRODUCTION")
        time.sleep(0.35)
        rec_res = recorder.stop_recording(status=RecordingStatus.COMPLETED)
        assert rec_res is not None
        mesaenc_path = rec_res["filepath"]

        mock_client = MagicMock()
        mock_client.profile.model = "gemini-3.8-flash"
        mock_resp = MagicMock()
        mock_resp.text = "S) OK\nO) OK\nA) OK\nP) OK"
        mock_cand = MagicMock()
        mock_cand.finish_reason = "STOP"
        mock_resp.candidates = [mock_cand]
        mock_client.client.models.generate_content.return_value = mock_resp

        validator = AudioProvenanceValidator(key_store=self.key_store)
        processor = AudioProcessor(mock_client)

        # 1. PRODUCTION 環境での正規送信 -> 成功・Temp/ に 1 バイトも生成されない
        send_ok = processor.process_audio(
            mesaenc_path,
            prompt_text="SOAP",
            validator=validator,
            current_env="PRODUCTION",
        )
        self.assertTrue(send_ok["success"], f"Unexpected failure: {send_ok}")
        self.assertEqual(os.listdir(self.temp_dir), [])
        audio_part = mock_client.client.models.generate_content.call_args[1]["contents"][-1]
        self.assertEqual(audio_part.inline_data.mime_type, "audio/ogg")
        self.assertEqual(audio_part.inline_data.data[:4], b"OggS")

        # 2. PROD .mesaenc を「外部音声」として TEST 環境で送信試行 -> 同意ありでも絶対拒否！
        mock_client.client.models.generate_content.reset_mock()
        send_cross = processor.process_audio(
            mesaenc_path,
            prompt_text="SOAP",
            is_external=True,
            validator=validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertFalse(send_cross["success"])
        self.assertEqual(send_cross["error_code"], "PROVENANCE_REJECTED")
        self.assertEqual(send_cross["status"], ProvenanceStatus.VERIFIED_PROD.value)
        mock_client.client.models.generate_content.assert_not_called()

        # 3. key_store=None の validator に .mesaenc を外部音声として渡しても未署名格下げせず拒否！
        val_no_ks = AudioProvenanceValidator()
        with open(mesaenc_path, "rb") as fh:
            st_noks, _ = val_no_ks.validate_in_memory(fh.read(), filename="renamed.dat", is_external=True)
        self.assertEqual(st_noks, ProvenanceStatus.UNVERIFIABLE_KEY_ID)

    def test_write_error_in_encrypted_mode_does_not_forge_final_or_rename(self) -> None:
        """暗号化録音中の書き込みエラー時は is_final=1 を偽装せず、リネームもせず RuntimeError とすること。"""
        recorder = AudioRecorder(
            output_dir=str(self.records_dir),
            key_store=self.key_store,
            chunk_seconds=0.15,
        )
        recorder.start_recording(env="PRODUCTION")
        temp_path = recorder.filepath
        assert temp_path is not None
        # 1 フレーム以上フラッシュされるまで待つ
        time.sleep(0.35)
        recorder.write_error = IOError("Simulated disk full")

        with self.assertRaises(RuntimeError) as ctx:
            recorder.stop_recording(status=RecordingStatus.COMPLETED)
        self.assertIn("録音データの書き込み中にエラーが発生しました", str(ctx.exception))
        # 正式名へリネームされず temp_recording_... のまま、かつ is_final=0 (INCOMPLETE_CRASH) であること
        self.assertTrue(os.path.exists(temp_path))
        dec = decrypt_and_verify_mesaenc_file(temp_path, self.key_store, allow_incomplete_crash=True)
        self.assertEqual(dec.status, ContainerStatus.INCOMPLETE_CRASH)
        self.assertGreaterEqual(dec.frame_count, 1)


class TestMicDialogInMemoryTestRecording(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.tmp.name
        self.cm = ConfigManager()
        self._p_ctk = patch("customtkinter.windows.ctk_tk.CTk._windows_set_titlebar_color")
        self._p_top = patch("customtkinter.windows.ctk_toplevel.CTkToplevel._windows_set_titlebar_color")
        self._p_ctk.start()
        self._p_top.start()

    def tearDown(self) -> None:
        self._p_top.stop()
        self._p_ctk.stop()
        if self.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        try:
            self.tmp.cleanup()
        except Exception:
            pass

    @patch("sounddevice.query_devices", return_value=[])
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_in_memory_mic_test_creates_zero_files_and_clears_buffer_on_close(self, _apis, _devs) -> None:
        with patch("audio_recorder.sd.check_input_settings", return_value=None), \
             patch("audio_recorder.sd.InputStream", side_effect=lambda *a, **kw: _SyntheticInputStream(*a, **kw)), \
             patch("mic_dialog_ctk.sd.play") as mock_play, \
             patch("mic_dialog_ctk.sd.stop"):
            dlg = mic_dialog_ctk.MicrophoneSettingsDialog(config_manager=self.cm)
            dlg.withdraw()

            self.assertTrue(dlg.test_recorder.in_memory)
            self.assertEqual(os.listdir(dlg.temp_dir), [])

            # テスト録音開始 -> 0.25秒後に完了 -> Temp/ に 1 ファイルも作られない
            dlg.start_mic_test()
            self.assertTrue(dlg.is_test_recording)
            time.sleep(0.25)
            dlg._finish_mic_test()

            self.assertFalse(dlg.is_test_recording)
            self.assertEqual(os.listdir(dlg.temp_dir), [])
            self.assertIsNone(dlg.test_audio_path)
            buf_ref = dlg._test_pcm_buffer
            self.assertIsInstance(buf_ref, bytearray)
            assert buf_ref is not None
            self.assertGreater(len(buf_ref), 0)

            # オンメモリ再生が正常に呼ばれること
            dlg.play_test_audio()
            mock_play.assert_called_once()
            played_arr = mock_play.call_args[0][0]
            self.assertGreater(len(played_arr), 0)

            # キャンセル／クローズでバッファが確実にゼロ埋め解放されること
            dlg.cancel_and_close()
            self.assertIsNone(dlg._test_pcm_buffer)
            self.assertEqual(len(buf_ref), 0)
            self.assertEqual(os.listdir(dlg.temp_dir), [])

    @patch("sounddevice.query_devices", return_value=[])
    @patch("sounddevice.query_hostapis", return_value=[])
    def test_mid_stop_and_selection_change_and_save_close_clear_buffer(self, _apis, _devs) -> None:
        with patch("audio_recorder.sd.check_input_settings", return_value=None), \
             patch("audio_recorder.sd.InputStream", side_effect=lambda *a, **kw: _SyntheticInputStream(*a, **kw)), \
             patch("mic_dialog_ctk.sd.stop"):
            dlg = mic_dialog_ctk.MicrophoneSettingsDialog(config_manager=self.cm)
            dlg.withdraw()

            # 途中停止でもオンメモリ再生用バッファが保持され、ファイルは作られない
            dlg.start_mic_test()
            time.sleep(0.2)
            dlg.stop_test_audio()
            buf1 = dlg._test_pcm_buffer
            self.assertIsInstance(buf1, bytearray)
            assert buf1 is not None
            self.assertGreater(len(buf1), 0)
            self.assertEqual(os.listdir(dlg.temp_dir), [])

            # マイク選択変更でバッファがゼロ埋め解放されること
            dlg._on_mic_selection_changed(dlg.device_items[0]["label"])
            self.assertIsNone(dlg._test_pcm_buffer)
            self.assertEqual(len(buf1), 0)

            # 再録音後に save_and_close() で確実にゼロ埋め解放されること
            dlg.start_mic_test()
            time.sleep(0.2)
            dlg._finish_mic_test()
            buf2 = dlg._test_pcm_buffer
            self.assertIsInstance(buf2, bytearray)
            assert buf2 is not None
            self.assertGreater(len(buf2), 0)

            dlg.save_and_close()
            self.assertIsNone(dlg._test_pcm_buffer)
            self.assertEqual(len(buf2), 0)
            self.assertEqual(os.listdir(dlg.temp_dir), [])


if __name__ == "__main__":
    unittest.main()
