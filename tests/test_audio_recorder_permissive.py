"""
MeSA AudioRecorder & SafeWaveWriter 単体テスト (Python 3.14.8 / Windows x64)
実マイク入力、SafeWaveWriterヘッダ整合性、非ブロッキングVUキューの検証
"""

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave
import numpy as np
import sounddevice as sd
from safe_wave_writer import SafeWaveWriter, RecordingStatus
from audio_recorder import AudioRecorder


def _has_real_input_device() -> bool:
    try:
        sd.check_input_settings(channels=1, dtype="int16", samplerate=16000)
        return True
    except Exception:
        return False


class _FakeInputStream:
    """ヘッドレス CI 環境用の合成 16kHz PCM 入力ストリーム"""

    def __init__(self, samplerate=16000, channels=1, dtype="int16", device=None, callback=None, **_kwargs):
        self.samplerate = samplerate
        self.channels = channels
        self.callback = callback
        self.active = False
        self._thread = None

    def start(self):
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        chunk_frames = max(1, int(self.samplerate * 0.05))
        sample_block = np.full((chunk_frames, self.channels), 120, dtype=np.int16)
        while self.active:
            if self.callback:
                try:
                    self.callback(sample_block, chunk_frames, None, None)
                except Exception:
                    pass
            time.sleep(0.05)

    def stop(self):
        self.active = False
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None

    def close(self):
        self.stop()


class TestPermissiveAudioRecorder(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="mesa_test_rec_")
        self.recorder = AudioRecorder(output_dir=self.test_dir, sample_rate=16000, channels=1)
        self._audio_patchers = []
        if not _has_real_input_device():
            p_check = patch("audio_recorder.sd.check_input_settings", return_value=None)
            p_stream = patch("audio_recorder.sd.InputStream", side_effect=lambda *a, **kw: _FakeInputStream(*a, **kw))
            p_check.start()
            p_stream.start()
            self._audio_patchers.extend([p_check, p_stream])

    def tearDown(self):
        try:
            if self.recorder.is_recording:
                try:
                    self.recorder.stop_recording()
                except Exception:
                    pass
        finally:
            for p in reversed(getattr(self, "_audio_patchers", [])):
                p.stop()
        if os.path.exists(self.test_dir):
            shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_01_safewavewriter_header_and_flush(self):
        """SafeWaveWriter が有効なRIFFヘッダを逐次書き出し、waveモジュールで正常読込できること"""
        wav_path = os.path.join(self.test_dir, "test_safe.wav")
        writer = SafeWaveWriter(wav_path, samplerate=16000, channels=1, sampwidth=2)
        
        # 16000サンプル (1秒分) 書き込み
        pcm_block = b"\x10\x00" * 16000
        writer.write_frames(pcm_block)
        writer.close()

        self.assertTrue(os.path.exists(wav_path))
        with wave.open(wav_path, "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getnframes(), 16000)

    def test_02_safewavewriter_repair_interrupted_file(self):
        """ヘッダ更新前に中断されたファイル（サイズ不整合）をSafeWaveWriter.repair_wav_headerで修復できること"""
        corrupted_path = os.path.join(self.test_dir, "test_interrupted.wav")
        # 44バイトの初期ヘッダ（datasize=0）を書き、その後に生データを書き込むがヘッダは未更新
        writer = SafeWaveWriter(corrupted_path, samplerate=16000, channels=1, sampwidth=2)
        # raw file に直接書き込み（ヘッダ未更新シミュレーション）
        writer.file.seek(44)
        writer.file.write(b"\x00\x00" * 8000)
        writer.file.flush()
        writer.file.close()

        # 修復実行
        repaired = SafeWaveWriter.repair_wav_header(corrupted_path)
        self.assertTrue(repaired)

        # 修復後のファイルをwaveモジュールで検証
        with wave.open(corrupted_path, "rb") as wf:
            self.assertEqual(wf.getnframes(), 8000)

    def test_03_real_mic_recording_and_vu_queue(self):
        """実機マイクによる1秒録音、VUキューの非ブロッキング動作、停止時の正常WAV確定"""
        started = self.recorder.start_recording(env="TEST")
        self.assertTrue(started, "録音ストリームが正常に開始されること")
        self.assertTrue(self.recorder.is_recording)

        # 約1秒間待機しながらVUキューの取得をテスト
        t0 = time.time()
        vu_readings = []
        while time.time() - t0 < 1.0:
            time.sleep(0.05)
            try:
                vol = self.recorder.vu_queue.get_nowait()
                vu_readings.append(vol)
            except Exception:
                pass

        # 録音停止
        result = self.recorder.stop_recording()
        self.assertIsNotNone(result)
        self.assertFalse(self.recorder.is_recording)

        # 出力ファイル検証
        final_path = result["filepath"]
        self.assertTrue(os.path.exists(final_path))
        self.assertTrue(result["filename"].startswith("20"))
        self.assertIn("_TEST_", result["filename"])

        with wave.open(final_path, "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertGreater(wf.getnframes(), 8000, "1秒前後（8000フレーム以上）収録されていること")

        # VUメーター値が取得できていること
        self.assertGreater(len(vu_readings), 0, "録音中に非ブロッキングVUキューから値が取得できていること")

    def test_04_stop_and_rerecord_cycle(self):
        """録音 $\to$ 停止 $\to$ 再録音 $\to$ 停止 のサイクルで2つの独立した有効WAVが生成されること"""
        # 1回目の録音
        self.recorder.start_recording(env="TEST")
        time.sleep(0.5)
        res1 = self.recorder.stop_recording()
        self.assertTrue(os.path.exists(res1["filepath"]))

        # 2回目の録音
        self.recorder.start_recording(env="TEST")
        time.sleep(0.5)
        res2 = self.recorder.stop_recording()
        self.assertTrue(os.path.exists(res2["filepath"]))

        self.assertNotEqual(res1["filepath"], res2["filepath"], "異なるファイル名で2ファイル保存されること")

        # 双方とも破損のない正常なWAVであること
        for path in (res1["filepath"], res2["filepath"]):
            with wave.open(path, "rb") as wf:
                self.assertGreater(wf.getnframes(), 4000)

    def test_05_clean_shutdown_during_recording(self):
        """録音中に急な stop_recording が呼ばれた場合でもリソースが安全に解放されること"""
        self.recorder.start_recording(env="TEST")
        time.sleep(0.3)
        res = self.recorder.stop_recording()
        self.assertFalse(self.recorder.is_recording)
        self.assertIsNone(self.recorder._stream)
        self.assertIsNone(self.recorder._writer_thread)
        self.assertTrue(os.path.exists(res["filepath"]))

    def test_06_real_mic_recording_prod_environment(self):
        """本番環境(PRODUCTION)での録音開始・確定リネーム(_PROD_)およびMESA署名付与の結合検証"""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus

        test_key_info = {
            "hmac_key": "C" * 64,
            "key_id": "9876543210fedcba",
        }

        # 1. 本番録音開始
        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started, "本番録音ストリームが正常に開始されること")
        self.assertEqual(self.recorder.env, "PRODUCTION", "内部環境変数は PRODUCTION に統一されていること")
        self.assertTrue(self.recorder.is_recording)

        # 録音中の一時ファイル確認
        temp_path = self.recorder.filepath
        self.assertTrue(os.path.exists(temp_path))
        self.assertTrue(os.path.basename(temp_path).startswith("temp_recording_PROD_"))

        # 約0.6秒間録音
        time.sleep(0.6)

        # 2. 録音停止
        res = self.recorder.stop_recording()
        self.assertIsNotNone(res, "stop_recording が例外なく正常な結果辞書を返却すること")
        self.assertFalse(self.recorder.is_recording)

        final_path = res["filepath"]
        final_fname = res["filename"]

        # 3. ファイル確定・リネーム・一時ファイル消去の検証
        self.assertTrue(os.path.exists(final_path), "確定WAVファイルが存在すること")
        self.assertFalse(os.path.exists(temp_path), "temp_recording_PROD_ 一時ファイルが残存せずリネームされていること")
        self.assertTrue(final_fname.startswith("20"), "日付時刻から始まるファイル名であること")
        self.assertIn("_PROD_", final_fname, "ファイル名タグは _PROD_ であること")
        self.assertTrue(final_fname.endswith(".wav"))

        # 4. 有効なWAVデータであることの検証
        with wave.open(final_path, "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertGreater(wf.getnframes(), 4000)

        # 5. MESAチャンクに本番環境(VERIFIED_PROD)署名が正しく埋め込まれていることの検証
        validator = AudioProvenanceValidator(
            active_key=test_key_info["hmac_key"],
            active_key_id=test_key_info["key_id"],
        )
        with open(final_path, "rb") as f:
            raw_bytes = f.read()
        prov_status, prov_details = validator.validate_in_memory(raw_bytes, filename=final_fname)
        self.assertEqual(prov_status, ProvenanceStatus.VERIFIED_PROD, "本番署名が付与され VERIFIED_PROD として検証されること")
        self.assertEqual(prov_details.get("origin_env"), 1, "MESAチャンク内の OriginEnv が 1 (PRODUCTION) であること")
        self.assertEqual(prov_details.get("env"), "PROD")
        self.assertEqual(res.get("status"), RecordingStatus.UNKNOWN, "引数なしstop_recording()のデフォルトはUNKNOWN")
        self.assertEqual(prov_details.get("recording_status"), RecordingStatus.UNKNOWN, "MESAチャンク記録値もUNKNOWN")



    def test_07_stop_recording_explicit_completed(self):
        """明示的にCOMPLETEDを指定し、異常がなければMESA v2チャンクにCOMPLETEDとして記録されること"""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}

        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        time.sleep(0.4)

        res = self.recorder.stop_recording(status=RecordingStatus.COMPLETED)
        self.assertIsNotNone(res)
        self.assertEqual(res.get("status"), RecordingStatus.COMPLETED)

        validator = AudioProvenanceValidator(active_key=test_key_info["hmac_key"], active_key_id=test_key_info["key_id"])
        with open(res["filepath"], "rb") as f:
            raw = f.read()
        prov_status, prov_details = validator.validate_in_memory(raw, filename=res["filename"])
        self.assertEqual(prov_status, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(prov_details.get("recording_status"), RecordingStatus.COMPLETED)

    def test_08_stop_recording_explicit_interrupted(self):
        """明示的にINTERRUPTEDを指定した場合、正常確定されてもMESA v2チャンクにINTERRUPTEDとして記録されること"""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}

        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        time.sleep(0.4)

        res = self.recorder.stop_recording(status=RecordingStatus.INTERRUPTED)
        self.assertIsNotNone(res)
        self.assertEqual(res.get("status"), RecordingStatus.INTERRUPTED)

        validator = AudioProvenanceValidator(active_key=test_key_info["hmac_key"], active_key_id=test_key_info["key_id"])
        with open(res["filepath"], "rb") as f:
            raw = f.read()
        prov_status, prov_details = validator.validate_in_memory(raw, filename=res["filename"])
        self.assertEqual(prov_status, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(prov_details.get("recording_status"), RecordingStatus.INTERRUPTED)

    def test_09_callback_error_and_input_overflow_detection(self):
        """callback例外およびPortAudio input_overflowが正しく検知・記録されること"""
        class DummyStatus:
            input_overflow = True
            def __str__(self):
                return "input_overflow_detected"

        started = self.recorder.start_recording(env="TEST")
        self.assertTrue(started)
        self.assertFalse(self.recorder.input_overflow_detected)
        self.assertIsNone(self.recorder.callback_error)

        # 1. input_overflow の検知
        dummy_pcm = np.zeros(160, dtype=np.int16)
        self.recorder._callback(dummy_pcm, 160, None, DummyStatus())
        self.assertTrue(self.recorder.input_overflow_detected)

        # 2. callback 例外の検知
        def failing_put(_):
            raise RuntimeError("Queue failure test")
        self.recorder.q.put = failing_put
        self.recorder._callback(dummy_pcm, 160, None, None)
        self.assertIsNotNone(self.recorder.callback_error)
        self.assertIn("Queue failure test", str(self.recorder.callback_error))

    def test_10_callback_anomaly_forces_interrupted_on_completed_request(self):
        """callback異常検知時、呼び出し元がCOMPLETEDを指定してもINTERRUPTEDへフォールバックして確定すること"""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}

        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        time.sleep(0.3)

        # callback 例外を模擬注入
        self.recorder.callback_error = RuntimeError("Dropped frame in callback")

        # 呼び出し元は COMPLETED を要求
        res = self.recorder.stop_recording(status=RecordingStatus.COMPLETED)
        self.assertIsNotNone(res)
        # 異常検知により INTERRUPTED へ安全に倒れること
        self.assertEqual(res.get("status"), RecordingStatus.INTERRUPTED)

        # WAVファイル自体は確定され、MESAチャンク内のステータスも INTERRUPTED であること
        self.assertTrue(os.path.exists(res["filepath"]))
        validator = AudioProvenanceValidator(active_key=test_key_info["hmac_key"], active_key_id=test_key_info["key_id"])
        with open(res["filepath"], "rb") as f:
            raw = f.read()
        prov_status, prov_details = validator.validate_in_memory(raw, filename=res["filename"])
        self.assertEqual(prov_status, ProvenanceStatus.VERIFIED_PROD)
        self.assertEqual(prov_details.get("recording_status"), RecordingStatus.INTERRUPTED)

    def test_11_writer_write_error_handling(self):
        """writer書き込みエラー時はMESA署名を付けず、正式リネームせず、.metaを保持してRuntimeErrorを送出すること"""
        from audio_provenance_validator import AudioProvenanceValidator, ProvenanceStatus
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}

        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        temp_wav = self.recorder.filepath
        temp_meta = self.recorder.meta_filepath
        self.assertTrue(os.path.exists(temp_wav))
        self.assertTrue(os.path.exists(temp_meta))

        # 書き込みエラーをシミュレート
        self.recorder.write_error = IOError("Disk I/O error simulated")

        with self.assertRaises(RuntimeError) as ctx:
            self.recorder.stop_recording(status=RecordingStatus.COMPLETED)
        self.assertIn("録音データの書き込み中にエラーが発生しました", str(ctx.exception))

        # 1. 正式リネームされず、一時WAVが残存すること
        self.assertTrue(os.path.exists(temp_wav))
        # 2. .meta が削除されずに残存すること
        self.assertTrue(os.path.exists(temp_meta))

        # 3. MESA署名チャンクが付与されていないこと (無署名標準WAVとしてヘッダ確定)
        validator = AudioProvenanceValidator(active_key=test_key_info["hmac_key"], active_key_id=test_key_info["key_id"])
        with open(temp_wav, "rb") as f:
            raw = f.read()
        prov_status, _ = validator.validate_in_memory(raw, filename=os.path.basename(temp_wav))
        self.assertEqual(prov_status, ProvenanceStatus.UNSIGNED_UNKNOWN)

    def test_12_close_failure_treated_as_uncompleted(self):
        """WAV確定・close処理が失敗した場合、正常終了として扱われずRuntimeErrorとなること"""
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}
        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        temp_wav = self.recorder.filepath
        temp_meta = self.recorder.meta_filepath

        # close処理で例外が発生するようにシミュレート (writerスレッドがclose時にエラーを補足)
        # _file_writing_thread の finally で close エラーが発生した場合
        # write_error に格納され、stop_recording で RuntimeError となる
        original_close = SafeWaveWriter.close
        def failing_close(writer_self, *args, **kwargs):
            raise IOError("Simulated close sync failure")

        SafeWaveWriter.close = failing_close
        try:
            with self.assertRaises(RuntimeError):
                self.recorder.stop_recording(status=RecordingStatus.COMPLETED)
            # 正式ファイル名へリネームされていないこと
            self.assertTrue(os.path.exists(temp_wav))
            self.assertTrue(os.path.exists(temp_meta))
        finally:
            SafeWaveWriter.close = original_close

    def test_13_cancel_recording_preserves_cleanup(self):
        """cancel_recording() の従来動作（一時ファイルおよび.metaの完全破棄）が維持されていること"""
        test_key_info = {"hmac_key": "C" * 64, "key_id": "9876543210fedcba"}
        started = self.recorder.start_recording(env="PRODUCTION", key_info=test_key_info)
        self.assertTrue(started)
        temp_wav = self.recorder.filepath
        temp_meta = self.recorder.meta_filepath
        self.assertTrue(os.path.exists(temp_wav))
        self.assertTrue(os.path.exists(temp_meta))

        self.recorder.cancel_recording()

        self.assertFalse(self.recorder.is_recording)
        self.assertFalse(os.path.exists(temp_wav), "一時WAVが完全に削除されていること")
        self.assertFalse(os.path.exists(temp_meta), "一時.metaが完全に削除されていること")
        self.assertIsNone(self.recorder.filepath)
        self.assertIsNone(self.recorder.filename)

    def test_14_multi_recording_session_state_isolation(self):
        """複数回録音を開始した場合、前回のcallback異常フラグ・エラーが次のセッションに残らないこと"""
        # 1回目の録音で異常を発生させる
        self.recorder.start_recording(env="TEST")
        self.recorder.callback_error = RuntimeError("Old callback error")
        self.recorder.input_overflow_detected = True
        self.recorder.write_error = IOError("Old write error")
        try:
            self.recorder.stop_recording()
        except RuntimeError:
            pass

        # 2回目の録音開始
        self.recorder.start_recording(env="TEST")
        self.assertIsNone(self.recorder.callback_error, "前回の callback_error がクリアされていること")
        self.assertFalse(self.recorder.input_overflow_detected, "前回の input_overflow_detected がリセットされていること")
        self.assertIsNone(self.recorder.write_error, "前回の write_error がクリアされていること")
        self.assertEqual(self.recorder._target_status, RecordingStatus.UNKNOWN)
        self.recorder.stop_recording()


if __name__ == "__main__":
    unittest.main()
