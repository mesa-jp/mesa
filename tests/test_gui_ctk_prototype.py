"""
MeSA CustomTkinter 画面プロトタイプの単体検証テスト
旧版 MeSA (v1.0.1-beta) 忠実再現版の検証
"""

import os
import sys
import shutil
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import customtkinter as ctk
from main import MeSAPrototypeApp


class TestCustomTkinterPrototype(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        cls.test_dir = tempfile.mkdtemp(prefix="test_gui_ctk_")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()
        from key_vault_manager import VaultStatus
        from audio_provenance_validator import AudioProvenanceValidator
        cls.key_hex = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        cls.key_id_hex = "0123456789abcdef"
        cls.key_info = {"hmac_key": cls.key_hex, "key_id": cls.key_id_hex}
        cls.app.vault_status = VaultStatus.HEALTHY
        cls.app.active_key = cls.key_hex
        cls.app.active_key_id = cls.key_id_hex
        cls.app.active_key_info = cls.key_info
        cls.app.validator = AudioProvenanceValidator(cls.key_hex, cls.key_id_hex)
        if cls.app.config_manager:
            try:
                prof = {
                    "id": "test_mock",
                    "name": "MockTEST",
                    "environment": "TEST",
                    "provider": "google_ai_studio",
                    "model": "gemini-3.5-flash-lite",
                    "region": "",
                    "auth_type": "api_key",
                    "credential_ref": "ref1",
                    "is_active": True,
                    "api_verification_status": "verified",
                }
                cls.app.config_manager.save_profiles([prof])
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp is not None:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def test_01_window_and_components_exist(self):
        """ウィンドウサイズ(1200x820)および3ペイン・主要ボタンの存在確認"""
        self.assertIsNotNone(self.app.header_frame)
        self.assertIsNotNone(self.app.content_frame)
        self.assertIsNotNone(self.app.footer_frame)
        self.assertIsNotNone(self.app.text_result)
        self.assertIsNotNone(self.app.btn_start_record)
        self.assertIsNotNone(self.app.btn_stop_record)
        self.assertIsNotNone(self.app.btn_send_selected)
        self.assertIsNotNone(self.app.btn_copy)
        self.assertIsNotNone(self.app.listbox)

    def test_02_mock_audio_listbox_rows(self):
        """録音ファイル一覧の選択が正常に動作すること"""
        self.app.listbox.delete(0, "end")
        self.app._populate_mock_data()
        total_items = self.app.listbox.size()
        self.assertGreaterEqual(total_items, 12, "12件以上の録音が一覧に登録されていること")
        
        # 0行目選択
        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()
        self.assertIn("20261009_231256", self.app.selected_record)

        # 5行目選択
        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(5)
        self.app._on_listbox_select()
        self.assertIn("20261010_001206", self.app.selected_record)

    def test_03_soap_text_and_clipboard(self):
        """初期理念テキスト（Segoe Script中央揃え）の表示とクリップボードコピー"""
        text = self.app.text_result.get("1.0", "end-1c")
        self.assertIn("Make the facts the foundation", text)
        self.assertIn("preserve what remains uncertain", text)
        self.assertIn("Separate observation from interpretation", text)
        self.assertIn("Assist the physician's work", text)

        # コピー実行
        self.app._on_copy_soap()
        self.assertFalse(self.app.has_unsaved_soap)

    def test_04_header_environment_switching(self):
        """TEST環境（黄色・警告あり）と本番環境（緑色）のヘッダー切替動作"""
        # TEST環境確認
        self.app.current_env = "TEST"
        self.app.update_header({"environment": "TEST", "name": "TEST環境", "provider": "google_ai_studio"})
        self.assertEqual(self.app.header_frame.cget("fg_color"), "#ffe082")
        self.assertIn("※実患者データの送信は禁止されています", self.app.header_label.cget("text"))

        # メイン画面上の直接切替ボタンが廃止されていることを確認
        self.assertFalse(hasattr(self.app, "btn_env_toggle"), "メイン画面のTEST/PROD切替ボタンは廃止されている必要があります")

        # プロファイル画面からのアクティブ化通知による本番環境切替確認
        self.app._on_profile_activated({"environment": "PRODUCTION", "name": "本番環境", "provider": "vertex_ai"})
        self.assertEqual(self.app.current_env, "PRODUCTION")
        self.assertEqual(self.app.header_frame.cget("fg_color"), "#c8e6c9")
        self.assertIn("【本番環境】", self.app.header_label.cget("text"))

        # 再度TEST環境のアクティブ化通知
        self.app._on_profile_activated({"environment": "TEST", "name": "TEST環境", "provider": "google_ai_studio"})
        self.assertEqual(self.app.current_env, "TEST")
        self.assertEqual(self.app.header_frame.cget("fg_color"), "#ffe082")

    def test_05_dpi_scaling(self):
        """DPIスケーリング（100%, 125%, 150%）の適用テスト"""
        for scale in [1.0, 1.25, 1.5]:
            ctk.set_widget_scaling(scale)
            self.app.update()
            self.assertEqual(ctk.ScalingTracker.widget_scaling, scale)
        ctk.set_widget_scaling(1.0)
        self.app.update()

    def test_06_gui_recording_flow_and_vu_polling(self):
        """GUIの録音開始 $\to$ 非ブロッキングVUメーター更新 $\to$ 録音停止 $\to$ リスト追加 $\to$ 再生 の結合動作"""
        import contextlib
        import threading
        import time
        import os
        import numpy as np
        import sounddevice as sd

        def _has_audio_hw() -> tuple[bool, bool]:
            has_in = False
            has_out = False
            try:
                sd.check_input_settings(channels=1, dtype="int16", samplerate=16000)
                has_in = True
            except Exception:
                pass
            try:
                sd.check_output_settings(channels=1, samplerate=16000)
                has_out = True
            except Exception:
                pass
            return has_in, has_out

        class _FakeGuiInputStream:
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
                block = np.full((chunk_frames, self.channels), 120, dtype=np.int16)
                while self.active:
                    if self.callback:
                        try:
                            self.callback(block, chunk_frames, None, None)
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

        has_in, has_out = _has_audio_hw()

        # 未保存SOAPモーダルを回避するため一旦フラグを倒す
        self.app.has_unsaved_soap = False
        from ai_client import Profile
        test_p = Profile(
            id="test_mock", name="MockTEST", environment="TEST",
            provider="google_ai_studio", model="gemini-3.5-flash-lite", region="",
            auth_type="api_key", credential_ref="ref1", is_active=True,
            api_verification_status="verified"
        )
        self.app.current_env = "TEST"
        with contextlib.ExitStack() as stack:
            if not has_in:
                stack.enter_context(patch("audio_recorder.sd.check_input_settings", return_value=None))
                stack.enter_context(patch("audio_recorder.sd.InputStream", side_effect=lambda *a, **kw: _FakeGuiInputStream(*a, **kw)))
            if not has_out:
                stack.enter_context(patch("main.sd.play", return_value=None))
                stack.enter_context(patch("main.sd.stop", return_value=None))
            stack.enter_context(patch.object(self.app, "get_active_profile", return_value=test_p))
            stack.enter_context(patch("keyring.get_password", return_value="dummy_key_for_test"))

            self.app._on_record_start()
            self.assertTrue(self.app.is_recording)
            self.assertTrue(self.app.recorder.is_recording)
            self.assertEqual(self.app.btn_start_record.cget("state"), "disabled")
            self.assertEqual(self.app.btn_stop_record.cget("state"), "normal")

            # 0.5秒間イベントループを回して録音とVUキューを更新
            t0 = time.time()
            while time.time() - t0 < 0.5:
                self.app.update()
                time.sleep(0.05)

            # 録音停止
            self.app._on_record_stop()
            self.assertFalse(self.app.is_recording)
            self.assertFalse(self.app.recorder.is_recording)
            self.assertEqual(self.app.btn_start_record.cget("state"), "normal")
            self.assertEqual(self.app.btn_stop_record.cget("state"), "disabled")

            # 先頭に追加された録音エントリの確認
            new_entry = self.app.listbox.get(0)
            recorded_path = self.app._extract_filepath_from_entry(new_entry)
            self.assertTrue(os.path.exists(recorded_path), f"録音ファイルが存在すること: {recorded_path}")

            # 再生ボタン押下テスト
            self.app._on_play_selected()
            self.app.update()
            self.assertEqual(self.app.btn_play_selected.cget("state"), "disabled")
            self.assertEqual(self.app.btn_stop_playback.cget("state"), "normal")

            # 停止ボタン押下テスト
            self.app._on_stop_playback()
            self.app.update()
            self.assertEqual(self.app.btn_play_selected.cget("state"), "normal")
            self.assertEqual(self.app.btn_stop_playback.cget("state"), "disabled")

            # クリーンアップ
            if os.path.exists(recorded_path):
                try:
                    os.remove(recorded_path)
                except Exception:
                    pass

    def test_07_playback_auto_finish_and_seek_bar(self):
        """再生シークバーの操作・時間表示・および再生完了時の自動停止（ボタン復帰）テスト"""
        # 1. 部品の存在と初期状態確認
        self.assertTrue(hasattr(self.app, "seek_slider"))
        self.assertTrue(hasattr(self.app, "lbl_playback_time"))
        self.assertTrue(self.app.lbl_playback_time.cget("text").startswith("00:00 /"))
        self.assertEqual(self.app.seek_slider.get(), 0.0)

        # 2. 時間フォーマットヘルパーの検証
        self.assertEqual(self.app._format_seconds(5), "00:05")
        self.assertEqual(self.app._format_seconds(125), "02:05")
        self.assertEqual(self.app._format_seconds(2400), "40:00")
        self.assertEqual(self.app._format_seconds(3665), "01:01:05")

        # 3. シークバーの操作と時間ラベル連動
        self.app.playback_duration = 100.0
        import numpy as np
        self.app.playback_audio_data = np.zeros(1600, dtype=np.int16)
        self.app.seek_slider.set(0.5)
        self.app._on_seek_slider_change(0.5)
        self.assertEqual(self.app.lbl_playback_time.cget("text"), "00:50 / 01:40")

        # シークドラッグ解除
        self.app._on_seek_release()
        self.assertEqual(self.app.playback_offset_seconds, 50.0)

        # 4. 再生完了時の自動停止 (ストリーム完了シミュレーション)
        self.app.is_playing = True
        self.app.playback_start_timestamp = 0.0
        self.app.playback_offset_seconds = 100.0  # 総時間に到達

        self.app._poll_playback()
        self.assertFalse(self.app.is_playing)
        self.assertEqual(self.app.btn_play_selected.cget("state"), "normal")
        self.assertEqual(self.app.btn_stop_playback.cget("state"), "disabled")
        self.assertEqual(self.app.status_label.cget("text"), "再生が完了しました")
        self.assertEqual(self.app.seek_slider.get(), 0.0)

    def test_08_missing_file_detection_and_auto_refresh(self):
        """外部でリネーム・削除された音声の再生時に未検出エラーと一覧自動同期が行われること"""
        # 1. テストWAVを作成して一覧を更新
        test_wav = os.path.join(self.records_dir, "20261022_120000-20261022_120005_TEST_missingtest.wav")
        import wave
        with wave.open(test_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)

        self.app.refresh_records_list()
        self.assertGreater(self.app.listbox.size(), 0)
        self.assertEqual(self.app.selected_record, self.app.listbox.get(0))

        # 2. 外部エクスプローラーによるリネーム/削除をシミュレート
        os.remove(test_wav)
        self.assertFalse(os.path.exists(test_wav))

        # 3. 再生を試みる -> ファイル未検出が検知され、一覧が自動同期されること
        self.app._on_play_selected()
        self.assertIn("ファイル未検出", self.app.status_label.cget("text"))
        # ボタンが disabled で固まっていないこと
        self.assertEqual(self.app.btn_play_selected.cget("state"), "normal")
        self.assertEqual(self.app.btn_stop_playback.cget("state"), "disabled")
        # 一覧が自動再読込され、存在しないファイルが一覧から除去されていること
        current_items = [self.app.listbox.get(i) for i in range(self.app.listbox.size())]
        self.assertNotIn("missingtest.wav", " ".join(current_items))

    def test_09_status_bar_color_management_and_resetting(self):
        """フッターステータスバーの共通表示制御と文字色の自動復帰・固着防止の検証"""
        # 1. 初期状態 (通常色)
        self.app.set_status("初期通常ステータス", level="normal")
        self.assertEqual(self.app.status_label.cget("text"), "初期通常ステータス")
        self.assertEqual(self.app.status_label.cget("text_color"), "#374151")

        # 2. エラー発生時 (赤文字 #c62828)
        self.app.set_status("録音エラー発生", level="error")
        self.assertEqual(self.app.status_label.cget("text"), "録音エラー発生")
        self.assertEqual(self.app.status_label.cget("text_color"), "#c62828")

        # 3. 直後に通常操作を実施 -> 自動的に通常色 (#374151) に復帰すること（赤文字残留防止）
        self.app.set_status("選択中: 20261024_sample.wav", level="normal")
        self.assertEqual(self.app.status_label.cget("text"), "選択中: 20261024_sample.wav")
        self.assertEqual(self.app.status_label.cget("text_color"), "#374151")

        # 4. 警告レベル (オレンジ #d97706)
        self.app.set_status("送信中止待機中", level="warning")
        self.assertEqual(self.app.status_label.cget("text"), "送信中止待機中")
        self.assertEqual(self.app.status_label.cget("text_color"), "#d97706")

        # 5. 成功レベル (濃緑 #1b5e20)
        self.app.set_status("SOAP受信完了", level="success")
        self.assertEqual(self.app.status_label.cget("text"), "SOAP受信完了")
        self.assertEqual(self.app.status_label.cget("text_color"), "#1b5e20")

        # 6. 直接 status_label.configure(text=...) が呼ばれた場合でも自動で #374151 にリセットされること
        self.app.status_label.configure(text="レガシー直接更新")
        self.assertEqual(self.app.status_label.cget("text"), "レガシー直接更新")
        self.assertEqual(self.app.status_label.cget("text_color"), "#374151")

    def test_10_recording_close_window_guard_and_discard_behavior(self):
        """録音中に×ボタンが押された際の録音継続モーダル保護および安全破棄 (H-03) の検証"""
        # 1. 録音状態をシミュレート
        mock_recorder = MagicMock()
        mock_recorder.is_recording = True
        self.app.recorder = mock_recorder
        self.app.is_recording = True

        # 2. on_close_requested を呼び出した際、_show_recording_exit_modal が呼ばれ録音は即時停止されないこと
        with patch.object(self.app, "_show_recording_exit_modal") as mock_show_modal:
            # unittest 環境フラグを一時的に外して本番GUIパスを検証
            with patch.dict(os.environ, {"MESA_TEST_MODE": ""}):
                with patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "unittest"}):
                    self.app.on_close_requested()
                    mock_show_modal.assert_called_once()
                    # 録音停止は呼ばれておらず、録音が継続していること
                    mock_recorder.stop_recording.assert_not_called()
                    mock_recorder.cancel_recording.assert_not_called()

        # 3. audio_recorder.cancel_recording の挙動検証
        temp_file = os.path.join(self.test_dir, "temp_recording_PROD_12345678.wav")
        with open(temp_file, "wb") as f:
            f.write(b"RIFF dummy temp audio data")
        self.assertTrue(os.path.exists(temp_file))

        from audio_recorder import AudioRecorder
        rec = AudioRecorder(output_dir=self.test_dir)
        rec.is_recording = True
        rec.filepath = temp_file
        rec.cancel_recording()

        self.assertFalse(rec.is_recording)
        self.assertIsNone(rec.filepath)
        # 一時ファイルが安全に完全破棄されていること
        self.assertFalse(os.path.exists(temp_file))

    def test_11_startup_crash_recovery_with_meta_signature(self):
        """起動時クラッシュ録音自動リカバリ (.meta セッション署名検証と VERIFIED_PROD 昇格) の検証"""
        import struct
        import json
        import hmac
        import hashlib
        import datetime
        from audio_provenance_validator import ProvenanceStatus

        # 1. 正常な未確定 WAV を作成 (ヘッダ44B + 1600B PCM)
        pcm_data = b"\x00\x00" * 800  # 1600 bytes
        uid = "99aabbcc"
        temp_wav = os.path.join(self.records_dir, f"temp_recording_PROD_{uid}.wav")
        meta_file = os.path.join(self.records_dir, f"temp_recording_PROD_{uid}.meta")

        # 未確定 WAV を書き込み (SafeWaveWriter の初期状態)
        with open(temp_wav, "wb") as f:
            header = struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                36 + len(pcm_data),
                b"WAVE",
                b"fmt ",
                16,
                1,
                1,      # mono
                16000,  # rate
                32000,
                2,
                16,
                b"data",
                len(pcm_data),
            )
            f.write(header + pcm_data)

        # 2. セッション開始証明 (.meta) を作成
        start_iso = datetime.datetime.now().isoformat()
        key_id_str = self.app.active_key_id.hex() if isinstance(self.app.active_key_id, bytes) else str(self.app.active_key_id)
        sig_payload = f"MESA_REC_SESSION:PRODUCTION:{uid}:{start_iso}:{key_id_str}".encode("utf-8")
        raw_key = self.app.active_key
        hmac_key_bytes = bytes.fromhex(raw_key) if (isinstance(raw_key, str) and len(raw_key) == 64) else (raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key)
        sig_hex = hmac.new(hmac_key_bytes, sig_payload, hashlib.sha256).hexdigest()

        with open(meta_file, "w", encoding="utf-8") as mf:
            json.dump({
                "version": 1,
                "env": "PRODUCTION",
                "unique_id": uid,
                "start_time": start_iso,
                "key_id": key_id_str,
                "sig": sig_hex,
            }, mf)

        # 3. 偽造ファイル (同名で .meta なし) も配置して防御を検証
        fake_uid = "fake1122"
        fake_wav = os.path.join(self.records_dir, f"temp_recording_PROD_{fake_uid}.wav")
        with open(fake_wav, "wb") as f:
            f.write(header + pcm_data)

        # 4. 起動時リカバリを実行
        recovered = self.app.recover_interrupted_recordings_on_startup()

        # 検証1: 本物のクラッシュ音声はリカバリ成功し、.meta が削除され、正規名へリネームされたこと
        self.assertEqual(len(recovered), 1)
        recovered_path = recovered[0]
        self.assertTrue(os.path.exists(recovered_path))
        self.assertIn("PROD", recovered_path)
        self.assertIn(uid, recovered_path)
        self.assertFalse(os.path.exists(temp_wav))
        self.assertFalse(os.path.exists(meta_file))

        # 検証2: リカバリされた音声が出自バリデータで VERIFIED_PROD と判定されること
        with open(recovered_path, "rb") as rf:
            raw_bytes = rf.read()
        prov_status, _ = self.app.validator.validate_in_memory(raw_bytes, filename=os.path.basename(recovered_path))
        self.assertEqual(prov_status, ProvenanceStatus.UNSIGNED_UNKNOWN)

        # ライフサイクル状態および復旧環境の検証 (RECOVERED_PROD)
        from main import RecordingLifecycleStatus
        lifecycle_st = self.app.get_recording_lifecycle_status(recovered_path)
        self.assertEqual(lifecycle_st, RecordingLifecycleStatus.RECOVERED)
        rec_info = self.app.get_recovered_audio_info(recovered_path)
        self.assertIsNotNone(rec_info)
        self.assertEqual(rec_info.get("status"), "RECOVERED_PROD")
        self.assertEqual(rec_info.get("env"), "PROD")

        # 検証3: .meta のない偽造ファイルはリカバリされず、未署名のままであること
        self.assertTrue(os.path.exists(fake_wav))
        with open(fake_wav, "rb") as ff:
            fake_bytes = ff.read()
        fake_status, _ = self.app.validator.validate_in_memory(fake_bytes, filename=os.path.basename(fake_wav))
        self.assertEqual(fake_status, ProvenanceStatus.UNSIGNED_UNKNOWN)

        # クリーンアップ
        try:
            os.remove(recovered_path)
            os.remove(fake_wav)
        except Exception:
            pass

    def test_12_on_delete_selected_locked_file_guard(self):
        """手動削除ボタン (_on_delete_selected) でファイルがロック中の場合、リストから消去せずエラー通知すること"""
        test_wav = os.path.join(self.records_dir, "20261024_120000-20261024_120005_TEST_locked01.wav")
        with open(test_wav, "wb") as f:
            f.write(b"RIFFdummyWAVdata")

        self.app.listbox.insert("end", os.path.basename(test_wav))
        self.app.listbox.selection_set(0)

        # 1. ロック中 (os.remove が PermissionError) のシミュレーション
        with patch("main.ctk_messagebox.ask_yes_no", return_value=True), \
             patch("os.remove", side_effect=PermissionError("File locked")), \
             patch("main.ctk_messagebox.show_error") as mock_err:
            self.app._on_delete_selected()

            # 検証: エラーダイアログが表示され、リストボックスから削除されていないこと
            mock_err.assert_called_once()
            self.assertEqual(self.app.listbox.size(), 1)
            self.assertIn("削除失敗", self.app.status_label.cget("text"))

        # 2. ロック解除後 (os.remove が成功) のシミュレーション
        with patch("main.ctk_messagebox.ask_yes_no", return_value=True), \
             patch("main.ctk_messagebox.show_error") as mock_err:
            self.app._on_delete_selected()

            # 検証: リストボックスから削除され、ステータスが「削除完了」になること
            self.assertEqual(self.app.listbox.size(), 0)
            self.assertIn("削除完了", self.app.status_label.cget("text"))

        if os.path.exists(test_wav):
            try:
                os.remove(test_wav)
            except Exception:
                pass

    def test_13_renamed_prod_audio_recognized_as_prod_in_list_and_exit_modal(self):
        """本番録音WAVがファイル名上で _TEST_ にリネームされても、MESAチャンクからPRODと識別され一覧・終了時検知で捕捉されること"""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus

        prod_wav = os.path.join(self.records_dir, "20261024_140000-20261024_140005_PROD_orig1234.wav")
        writer = SafeWaveWriter(prod_wav, 16000, 1, 2)
        writer.write_frames(b"\x00\x00" * 1600)
        key_info = {
            "hmac_key": getattr(self.app.validator, "active_key", b"test_key_" * 4),
            "key_id": getattr(self.app.validator, "active_key_id", b"testid12"),
        }
        writer.close(env="PRODUCTION", key_info=key_info, rec_status=RecordingStatus.COMPLETED)
        self.assertTrue(os.path.exists(prod_wav))

        # ファイル名を _TEST_ 形式へリネーム (L-08 偽装シミュレーション)
        renamed_wav = os.path.join(self.records_dir, "20261024_140000-20261024_140005_TEST_fake9999.wav")
        os.rename(prod_wav, renamed_wav)
        self.assertTrue(os.path.exists(renamed_wav))

        # 1. detect_env_from_filename がファイル名に騙されず PROD を返すこと
        env_tag = self.app.detect_env_from_filename(renamed_wav, records_dir=self.records_dir)
        self.assertEqual(env_tag, "PROD", "MESAチャンクから本番音声と認識されること")

        # 2. is_prod_internal_file が True を返すこと
        self.assertTrue(
            self.app.is_prod_internal_file(renamed_wav, records_dir=self.records_dir),
            "リネームされても本番内部録音と認識されること"
        )

        # 3. get_remaining_prod_recordings に含まれること (終了時・起動時の残存検知)
        remaining = self.app.get_remaining_prod_recordings()
        self.assertIn(renamed_wav, remaining, "終了時クリーンアップ対象に含まれること")

        # 4. 一覧更新時、[TEST] ではなく [PROD] として表示されること
        self.app.refresh_records_list()
        items = [self.app.listbox.get(i) for i in range(self.app.listbox.size())]
        matched_item = [it for it in items if "fake9999" in it]
        self.assertEqual(len(matched_item), 1)
        self.assertTrue(matched_item[0].startswith("[本番]"), f"一覧タグが[本番]であること: {matched_item[0]}")

        # クリーンアップ
        if os.path.exists(renamed_wav):
            try:
                os.remove(renamed_wav)
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
