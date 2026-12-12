"""
MeSA Step 4 送信統合および音声削除ポリシーの自動検証テストスイート
Python 3.14 / 完全寛容型ライセンス版

【検証項目】
1. TEST環境の3種類の送信操作 (通常送信で受領後自動削除 / 音声保持 / 外部音声保護) の検証
2. PROD環境におけるSOAP受領後の送信元WAV自動削除および未送信WAV保護の検証
3. 送信エラー (APIエラー / タイムアウト / 空応答 / キャンセル) 時の元WAV厳格保持の検証
4. PROD起動時クリーンアップにおけるTEST音声・外部音声・他形式の除外保護の検証
5. 録音一覧における [ENV][MM:SS] タグ表示およびファイルパス抽出の検証
6. 送信ボタン押下時の未コピーSOAP警告・保護の検証
7. 一時 Opus ファイルの安全な自動消去の検証
"""

import os
import json
import hmac
import hashlib
import sys
import time
import wave
import shutil
import tempfile
import unittest
import threading
from unittest.mock import MagicMock, patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import numpy as np
import customtkinter as ctk
from main import MeSAPrototypeApp
from audio_processor import (
    AudioSizeExceededError,
    AudioProcessor,
    AudioFileLockError,
    AudioCorruptionError,
    get_app_temp_dir,
)
from size_validator import MAX_RAW_OPUS_FILE_BYTES, INTERNAL_HTTP_PAYLOAD_CEILING_BYTES


class TestStep4TransmissionAndDeletionPolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.mkdtemp(prefix="mesa_step4_test_")
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        os.environ["MESA_RECORDS_DIR"] = cls.records_dir

        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()
        if cls.app.config_manager:
            try:
                profs = cls.app.config_manager.load_profiles()
                if profs:
                    profs[0]['is_active'] = True
                    cls.app.config_manager.save_profiles(profs)
            except Exception:
                pass

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        for f in os.listdir(self.records_dir):
            try:
                os.remove(os.path.join(self.records_dir, f))
            except Exception:
                pass
        self.app.has_unsaved_soap = False
        self.app.is_sending = False
        self.app.is_cancelling = False
        if hasattr(self.app, "transmission_queue"):
            while not self.app.transmission_queue.empty():
                try:
                    self.app.transmission_queue.get_nowait()
                except Exception:
                    break
        from key_vault_manager import VaultStatus
        self.app.vault_status = VaultStatus.HEALTHY
        self.app.active_key = b"\x01" * 32
        self.app.active_key_id = b"\x02" * 8
        from audio_provenance_validator import AudioProvenanceValidator
        self.app.validator = AudioProvenanceValidator(self.app.active_key, self.app.active_key_id)

    def _create_wav(self, filename: str, duration_sec: float = 1.0, env: str = "TEST", sign: bool = False, rec_status=None) -> str:
        path = os.path.join(self.records_dir, filename)
        if sign:
            from safe_wave_writer import SafeWaveWriter, RecordingStatus
            if rec_status is None:
                rec_status = RecordingStatus.COMPLETED
            writer = SafeWaveWriter(path, channels=1, samplerate=16000, sampwidth=2)
            num_frames = int(16000 * duration_sec)
            t = np.linspace(0, duration_sec, num_frames, endpoint=False)
            sine = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
            writer.write_frames(sine.tobytes())
            key_info = {"hmac_key": self.app.active_key, "key_id": self.app.active_key_id} if hasattr(self.app, "active_key") else None
            writer.close(env=env, key_info=key_info, rec_status=rec_status)
            return path
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            num_frames = int(16000 * duration_sec)
            t = np.linspace(0, duration_sec, num_frames, endpoint=False)
            sine = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
            wf.writeframes(sine.tobytes())
        return path

    def test_01_test_env_three_transmission_modes(self):
        """TEST環境の3種類の送信操作の検証"""
        self.app.current_env = "TEST"
        self.app.update_header()

        # 1. 通常送信モード: SOAP受領時に即時自動削除
        wav1 = self._create_wav("20261017_100000-20261017_100005_TEST_mode1.wav", 1.0)
        self.app.refresh_records_list()
        self.assertTrue(os.path.exists(wav1))

        mock_result1 = {"success": True, "text": "## SOAP テスト下書き 1", "finish_reason": "STOP"}
        self.app._on_transmission_finished(
            result=mock_result1, target_path=wav1, send_mode="normal", is_external=False
        )

        # SOAP受領時に元WAVが即時自動削除されること
        self.assertFalse(os.path.exists(wav1), "SOAP受領時に元WAVが即時自動削除されること")
        self.assertFalse(hasattr(self.app, "btn_confirm_delete"), "削除ボタンはUIに存在しないこと")
        self.assertTrue(self.app.has_unsaved_soap, "未保存SOAP保護フラグはTrueになること")

        # 2. 音声を残して送信モード
        wav2 = self._create_wav("20261017_100100-20261017_100105_TEST_mode2.wav", 1.0)
        self.app.refresh_records_list()
        mock_result2 = {"success": True, "text": "## SOAP テスト下書き 2", "finish_reason": "STOP"}
        self.app._on_transmission_finished(
            result=mock_result2, target_path=wav2, send_mode="keep_audio", is_external=False
        )

        # 音声を保持モードでは元WAVが確実に保持されること
        self.assertTrue(os.path.exists(wav2), "音声保持モードでは元WAVが保持されること")

        # 3. 外部音声ファイル送信モード
        ext_wav = os.path.join(self.test_dir, "external_voice_audio.wav")
        with wave.open(ext_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 8000)

        mock_result3 = {"success": True, "text": "## 外部音声 SOAP 下書き", "finish_reason": "STOP"}
        self.app._on_transmission_finished(
            result=mock_result3, target_path=ext_wav, send_mode="external", is_external=True
        )

        # 外部ファイルは絶対に削除・変更されないこと
        self.assertTrue(os.path.exists(ext_wav), "外部音声の元ファイルは保護され保持されること")

    def test_02_prod_env_auto_deletion_on_soap_receipt(self):
        """PROD環境: SOAP受領時に送信元WAVのみが即時自動削除され、未送信録音は保持されること"""
        self.app.current_env = "PRODUCTION"
        self.app.update_header()

        prod_wav1 = self._create_wav("20261017_110000-20261017_110005_PROD_item1.wav", 1.0)
        prod_wav2 = self._create_wav("20261017_110100-20261017_110105_PROD_item2.wav", 1.0)
        self.app.refresh_records_list()

        # item1 を送信完了
        mock_result = {"success": True, "text": "## PROD SOAP 下書き", "finish_reason": "STOP"}
        self.app._on_transmission_finished(
            result=mock_result, target_path=prod_wav1, send_mode="normal", is_external=False
        )

        # PRODではSOAP受領時に送信対象prod_wav1が即時自動削除される
        self.assertFalse(os.path.exists(prod_wav1), "PROD環境でSOAP受領時に送信元WAVが即時自動削除されること")
        self.assertTrue(os.path.exists(prod_wav2), "未送信のprod_wav2は安全に保護され残存すること")
        self.assertFalse(hasattr(self.app, "btn_confirm_delete"), "削除ボタンはUIに存在しないこと")
        self.assertTrue(self.app.has_unsaved_soap, "未保存SOAP保護フラグがTrueになること")

    def test_02b_header_deletion_policy_text(self):
        """ISSUE-C22: 本番環境ヘッダーの音声削除ポリシー表示文言が確定仕様と完全一致すること"""
        from ai_client import Profile
        prod_profile = Profile(
            id="prod_policy_test",
            name="本番運用プロファイル",
            environment="PRODUCTION",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="us-central1",
            auth_type="adc",
            credential_ref="",
            project_id="my-prod-project",
            is_active=True,
            api_verification_status="verified",
        )
        self.app.update_header(prod_profile)

        expected_policy = "音声削除ポリシー: SOAP受領時に音声自動削除 ｜ 終了時に残存本番音声の削除"
        self.assertEqual(self.app.current_env, "PRODUCTION")
        self.assertEqual(self.app.header_sub_label.cget("text"), expected_policy)
        self.assertIn(expected_policy, self.app.header_label.cget("text"))

    def test_03_error_and_cancellation_preserves_audio(self):
        """エラー・タイムアウト・429・空応答・キャンセル時に元WAVが絶対に削除されないこと"""
        self.app.current_env = "PRODUCTION"
        wav_err = self._create_wav("20261017_120000-20261017_120005_PROD_err.wav", 1.0)

        # 1. API エラー時
        err_res = {"success": False, "message": "API 503 Unavailable", "detail": "Service overloaded"}
        with patch("tkinter.messagebox.showerror"):
            self.app._on_transmission_finished(
                result=err_res, target_path=wav_err, send_mode="normal", is_external=False
            )
        self.assertTrue(os.path.exists(wav_err), "APIエラー発生時、元WAVが保持されること")

        # 2. 空応答時
        empty_res = {"success": True, "text": "   "}
        self.app._on_transmission_finished(
            result=empty_res, target_path=wav_err, send_mode="normal", is_external=False
        )
        self.assertTrue(os.path.exists(wav_err), "空応答時、元WAVが保持されること")

        # 3. ユーザーキャンセル時
        self.app.is_cancelling = True
        self.app._on_transmission_finished(
            result={"success": True, "text": "Cancelled"},
            target_path=wav_err,
            send_mode="normal",
            is_external=False,
        )
        self.assertTrue(os.path.exists(wav_err), "キャンセル時、元WAVが保持されること")

    def test_04_prod_cleanup_strict_whitelist_identification(self):
        """起動時PRODクリーンアップが現行正規PRODのみを削除し、TEST、旧形式、外部音声、非WAVを厳格に保護すること"""
        # 1. 現行命名規則に完全一致するPROD録音 (削除対象: 8桁hex)
        prod_normal = self._create_wav("20261017_130000-20261017_130005_PROD_abc12345.wav")
        prod_temp = self._create_wav("temp_recording_PROD_12345678.wav")

        # 2. 現行TEST録音 (保護対象: 絶対に削除されない)
        test_normal = self._create_wav("20261017_130100-20261017_130105_TEST_01234567.wav")
        test_temp = self._create_wav("temp_recording_TEST_89abcdef.wav")

        # 3. 旧形式 rec_... ファイル (保護対象: 後方互換性不要、現行仕様外のため削除されない)
        legacy_prod = self._create_wav("rec_20261017_130010_PROD.wav")
        legacy_test = self._create_wav("rec_20261017_130110_TEST.wav")

        # 4. 部分一致・不正形式ファイル (保護対象)
        ext_prod_like = self._create_wav("external_PROD.wav")
        notes_prod_like = self._create_wav("notes_PROD.wav")
        prefix_invalid = self._create_wav("prefix_20261017_130000-20261017_130005_PROD_abc12345.wav")
        suffix_invalid = self._create_wav("20261017_130000-20261017_130005_PROD_abc12345_extra.wav")
        bad_dt_format = self._create_wav("20261017-130005_PROD_abc12345.wav")
        non_hex_uid = self._create_wav("20261017_130000-20261017_130005_PROD_xyz67890.wav")

        # 5. 外部音声・非WAVファイル (保護対象)
        ext_audio = os.path.join(self.records_dir, "external_sample_rec.wav")
        with open(ext_audio, "wb") as f:
            f.write(b"dummy")
        other_txt = os.path.join(self.records_dir, "notes_PROD.txt")
        with open(other_txt, "w") as f:
            f.write("text note")

        # 6. 送信処理用使い捨て中間ファイル (Temp内: クリーンアップ対象)
        from audio_processor import get_app_temp_dir
        temp_dir = get_app_temp_dir()
        os.makedirs(temp_dir, exist_ok=True)
        temp_opus = os.path.join(temp_dir, "temp_opus_deadbeef.ogg")
        with open(temp_opus, "wb") as f:
            f.write(b"dummy_opus")
        temp_conv = os.path.join(temp_dir, "conv_audio_feedface.wav")
        with open(temp_conv, "wb") as f:
            f.write(b"dummy_wav")

        # M-03改定仕様: 残存PROD音声の検知 (自動削除は廃止)
        remaining = self.app.detect_remaining_prod_audio_on_startup()
        self.assertEqual(len(remaining), 2, "現行正規PRODの2件 (確定ファイル, 一時ファイル) が検知されること")

        # 起動時クリーンアップ実行 (中間ファイルのみ削除)
        purged = self.app.purge_prod_audio_on_startup()
        self.assertEqual(purged, 0, "録音WAVは削除されないため戻り値は0件であること")

        # 使い捨て中間ファイルが削除されたことの確認
        self.assertFalse(os.path.exists(temp_opus), "使い捨て一時Opusファイルは削除されること")
        self.assertFalse(os.path.exists(temp_conv), "外部変換一時WAVファイルは削除されること")

        # PROD録音WAVが自動削除されず安全に保持されたことの確認
        self.assertTrue(os.path.exists(prod_normal), "M-03仕様改定: 現行PROD確定録音は自動削除されず安全に保持されること")
        self.assertTrue(os.path.exists(prod_temp), "M-03仕様改定: 現行PROD一時録音は自動削除されず安全に保持されること")

        # 保護されたことの確認 (TEST、旧形式、部分一致、不正形式、非WAV)
        self.assertTrue(os.path.exists(test_normal), "TEST確定録音は保護されること")
        self.assertTrue(os.path.exists(test_temp), "TEST一時録音は保護されること")
        self.assertTrue(os.path.exists(legacy_prod), "旧形式PROD録音は現行仕様外のため削除されないこと")
        self.assertTrue(os.path.exists(legacy_test), "旧形式TEST録音は削除されないこと")
        self.assertTrue(os.path.exists(ext_prod_like), "external_PROD.wav は削除されないこと")
        self.assertTrue(os.path.exists(notes_prod_like), "notes_PROD.wav は削除されないこと")
        self.assertTrue(os.path.exists(prefix_invalid), "接頭辞付き不正ファイルは削除されないこと")
        self.assertTrue(os.path.exists(suffix_invalid), "接尾辞付き不正ファイルは削除されないこと")
        self.assertTrue(os.path.exists(bad_dt_format), "日時形式不正ファイルは削除されないこと")
        self.assertTrue(os.path.exists(non_hex_uid), "非HEX識別子ファイルは保護されること")
        self.assertTrue(os.path.exists(ext_audio), "外部録音ファイルは保護されること")
        self.assertTrue(os.path.exists(other_txt), "非WAVファイルは保護されること")

    def test_05_tag_display_and_filepath_extraction(self):
        """[ENV][MM:SS] タグ形式での表示とファイルパス抽出の正確性"""
        self._create_wav("20261017_140000-20261017_140015_TEST_abcdef01.wav", 15.0, sign=True)
        self.app.refresh_records_list()

        first_entry = self.app.listbox.get(0)
        self.assertTrue(
            first_entry.startswith("[テスト]"),
            f"エントリ先頭に [テスト] タグが付与されていること (実際: {first_entry})"
        )

        extracted_path = self.app._extract_filepath_from_entry(first_entry)
        self.assertTrue(os.path.exists(extracted_path), f"抽出されたパスが存在すること: {extracted_path}")
        self.assertTrue(extracted_path.endswith("20261017_140000-20261017_140015_TEST_abcdef01.wav"))

    def test_06_unsaved_soap_warning_before_send(self):
        """未コピーSOAPがある状態で送信ボタンを押すと警告が表示され、中断・続行が制御できること"""
        self.app.has_unsaved_soap = True

        # キャンセル（No）を選択した場合、送信が中断されること
        with patch("tkinter.messagebox.askyesno", return_value=False):
            can_proceed = self.app._check_unsaved_soap_before_send()
            self.assertFalse(can_proceed, "No選択時は送信が中断されること")
            self.assertTrue(self.app.has_unsaved_soap, "未保存フラグが維持されること")

        # 続行（Yes）を選択した場合、送信が許可され未保存フラグがリセットされること
        with patch("tkinter.messagebox.askyesno", return_value=True):
            can_proceed = self.app._check_unsaved_soap_before_send()
            self.assertTrue(can_proceed, "Yes選択時は送信が許可されること")
            self.assertFalse(self.app.has_unsaved_soap, "未保存フラグがリセットされること")

    def test_07_transient_opus_clean_cleanup(self):
        """送信処理後に一時 Opus ファイルが残存せず確実に消去されること"""
        temp_dir = get_app_temp_dir()
        before_files = set(os.listdir(temp_dir)) if os.path.exists(temp_dir) else set()

        wav_path = self._create_wav("20261017_150000-20261017_150005_TEST_tempchek.wav", sign=True)
        
        mock_client = MagicMock()
        mock_cand = MagicMock()
        mock_cand.finish_reason = "STOP"
        mock_resp = MagicMock(text="SOAP Generated", candidates=[mock_cand])
        mock_client.client.models.generate_content.return_value = mock_resp
        mock_client.models.generate_content.return_value = mock_resp
        processor = AudioProcessor(mock_client)
        
        res = processor.process_audio(
            wav_path,
            prompt_text="Format as SOAP",
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertTrue(res.get("success"))

        after_files = set(os.listdir(temp_dir)) if os.path.exists(temp_dir) else set()
        new_opus_files = [f for f in after_files - before_files if f.endswith(".ogg") or f.endswith(".opus")]
        self.assertEqual(len(new_opus_files), 0, "処理完了後に一時Opusファイルが残存していないこと")

    def test_08_actual_audio_recorder_naming_strict_whitelist(self):
        """audio_recorderの実命名ロジックで生成されるファイル名が現行ホワイトリストに完全一致すること"""
        import datetime
        import uuid

        # 1. 実際の audio_recorder.py 命名ロジックによる生成
        start_t = datetime.datetime(2026, 10, 18, 10, 30, 0)
        end_t = datetime.datetime(2026, 10, 18, 10, 32, 15)
        uid = uuid.uuid4().hex[:8]

        actual_prod_name = f"{start_t.strftime('%Y%m%d_%H%M%S')}-{end_t.strftime('%Y%m%d_%H%M%S')}_PROD_{uid}.wav"
        actual_test_name = f"{start_t.strftime('%Y%m%d_%H%M%S')}-{end_t.strftime('%Y%m%d_%H%M%S')}_TEST_{uid}.wav"
        actual_prod_temp = f"temp_recording_PROD_{uid}.wav"
        actual_test_temp = f"temp_recording_TEST_{uid}.wav"

        # 現行形式のホワイトリスト判定
        self.assertTrue(self.app.is_prod_internal_file(actual_prod_name))
        self.assertTrue(self.app.is_prod_internal_file(actual_prod_temp))
        self.assertFalse(self.app.is_prod_internal_file(actual_test_name))
        self.assertFalse(self.app.is_prod_internal_file(actual_test_temp))

        # 環境判定の検証 (現行形式のみ PROD/TEST、その他は UNKNOWN)
        self.assertEqual(self.app.detect_env_from_filename(actual_prod_name), "PROD")
        self.assertEqual(self.app.detect_env_from_filename(actual_prod_temp), "PROD")
        self.assertEqual(self.app.detect_env_from_filename(actual_test_name), "TEST")
        self.assertEqual(self.app.detect_env_from_filename(actual_test_temp), "TEST")

        # 2. 旧形式や不正形式が "UNKNOWN" と判定され、PROD認定されないこと
        self.assertFalse(self.app.is_prod_internal_file("rec_20261018_103000_PROD.wav"))
        self.assertEqual(self.app.detect_env_from_filename("rec_20261018_103000_PROD.wav"), "UNKNOWN")

        self.assertFalse(self.app.is_prod_internal_file("external_PROD.wav"))
        self.assertEqual(self.app.detect_env_from_filename("external_PROD.wav"), "UNKNOWN")

        self.assertFalse(self.app.is_prod_internal_file("notes_PROD.wav"))
        self.assertEqual(self.app.detect_env_from_filename("notes_PROD.wav"), "UNKNOWN")

    def test_09_exit_cleanup_removes_current_prod_and_preserves_others(self):
        """正常終了時のPROD残存クリーンアップが現行PRODのみを削除し、TESTや旧形式を保全すること"""
        p1 = self._create_wav("20261018_120000-20261018_120500_PROD_abcdef12.wav")
        legacy_p = self._create_wav("rec_20261018_120600_PROD.wav")
        t1 = self._create_wav("20261018_120700-20261018_120800_TEST_12345678.wav")
        ext = os.path.join(self.records_dir, "external_audio.wav")
        with open(ext, "wb") as f:
            f.write(b"dummy")

        # 残存 PROD ファイル一覧の取得 (現行PRODのみ検出)
        remaining = self.app.get_remaining_prod_recordings()
        self.assertEqual(len(remaining), 1, "現行PRODファイル1件のみが検出されること")
        self.assertIn(p1, remaining)
        self.assertNotIn(legacy_p, remaining)

        # 終了時モーダルでの削除処理をシミュレート
        for p in remaining:
            if os.path.exists(p):
                os.remove(p)

        self.assertFalse(os.path.exists(p1), "現行PROD録音は削除されること")
        self.assertTrue(os.path.exists(legacy_p), "旧形式PRODは現行仕様外のため削除されないこと")
        self.assertTrue(os.path.exists(t1), "TEST録音は保持されること")
        self.assertTrue(os.path.exists(ext), "外部音声は保持されること")

    def test_10_deletion_failure_does_not_mislead_user(self):
        """音声ファイルの自動削除失敗時、SOAP成功と削除失敗が分離され、ユーザーに警告されリストに残ること"""
        self.app.current_env = "PRODUCTION"
        self.app.update_header()

        prod_wav = self._create_wav("20261018_150000-20261018_150005_PROD_deadbeef.wav", 1.0)
        self.app.refresh_records_list()
        self.assertTrue(os.path.exists(prod_wav))

        mock_result = {"success": True, "text": "## 削除失敗テスト SOAP", "finish_reason": "STOP"}

        # os.remove をモックして PermissionError を発生させる (ファイルロックシミュレーション)
        with patch("os.remove", side_effect=PermissionError("File is locked by another process")):
            with patch("tkinter.messagebox.showwarning") as mock_warn:
                self.app._on_transmission_finished(
                    result=mock_result, target_path=prod_wav, send_mode="normal", is_external=False
                )
                # 1. showwarning が呼び出されて利用者に通知されたこと
                mock_warn.assert_called_once()
                args, _ = mock_warn.call_args
                self.assertIn("削除に失敗", args[1])

        # 2. ファイルは削除されず残存していること
        self.assertTrue(os.path.exists(prod_wav), "削除失敗時、ファイルは残存すること")

        # 3. リストボックスから勝手に消去されていないこと
        items = [self.app.listbox.get(i) for i in range(self.app.listbox.size())]
        self.assertTrue(any("deadbeef" in item for item in items), "削除失敗したファイルはリストボックスに残ること")

        # 4. status_label に警告が表示され、削除成功と誤認させないこと
        status_text = self.app.status_label.cget("text")
        self.assertIn("削除に失敗しました", status_text)
        self.assertIn("ファイルが残存しています", status_text)

    def test_11_external_directory_file_with_prod_name_is_protected(self):
        """外部ディレクトリに置かれた正規PROD名を持つ音声ファイルが保護されること"""
        ext_dir = tempfile.mkdtemp(prefix="mesa_external_dir_")
        try:
            ext_prod_wav = os.path.join(ext_dir, "20261018_160000-20261018_160005_PROD_eeff0011.wav")
            with open(ext_prod_wav, "wb") as f:
                f.write(b"dummy wav data")

            # records_dir を渡して検証 -> 外部ディレクトリのファイルなので False
            is_internal = self.app.is_prod_internal_file(ext_prod_wav, records_dir=self.records_dir)
            self.assertFalse(is_internal, "外部ディレクトリのPROD名ファイルは内部PRODと認定されないこと")

            # 外部音声として通常送信完了した場合でも、外部原本は削除されないこと
            mock_result = {"success": True, "text": "## 外部PROD名音声 SOAP", "finish_reason": "STOP"}
            self.app._on_transmission_finished(
                result=mock_result, target_path=ext_prod_wav, send_mode="external", is_external=True
            )
            self.assertTrue(os.path.exists(ext_prod_wav), "外部原本は絶対に削除されないこと")
        finally:
            shutil.rmtree(ext_dir, ignore_errors=True)

    def test_12_double_click_rapid_send_guard_and_single_execution(self):
        """C-08: 送信ボタン連打・二重呼出防止、is_sending排他ガード、1回のみのWorker起動と単一削除の検証"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_click = self._create_wav("20261019_100000-20261019_100005_TEST_rapidclick.wav", 1.0)
        self.app.refresh_records_list()
        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        # 1. 送信処理の入口で is_sending による排他ガードが機能していること
        self.app.is_sending = True
        with patch.object(self.app, "_start_transmission_thread") as mock_start:
            self.app._on_send_selected()
            mock_start.assert_not_called()
        self.app.is_sending = False

        # 2. 連続して素早く呼び出しても、送信スレッドの起動とAPIリクエストがそれぞれ1回だけであること
        with patch("keyring.get_password", return_value="dummy_key"), \
             patch("threading.Thread") as mock_thread_cls, \
             patch("main.AIClient") as mock_client_cls, \
             patch("audio_processor.AudioProcessor.process_audio", return_value={"success": True, "text": "SOAP OK", "finish_reason": "STOP"}) as mock_proc:

            mock_thread_instance = MagicMock()
            mock_thread_cls.return_value = mock_thread_instance

            # 2回連続で素早く呼び出し (連打シミュレーション)
            self.app._on_send_selected()
            self.app._on_send_selected()

            # 排他ロックにより、Thread生成および start は厳格に 1回 のみ実行されたこと
            self.assertEqual(mock_thread_cls.call_count, 1, "連打時でもスレッド生成は厳格に1回のみであること")
            self.assertEqual(mock_thread_instance.start.call_count, 1, "連打時でもスレッド起動は厳格に1回のみであること")
            self.assertTrue(self.app.is_sending, "送信中は is_sending が True を維持すること")

            # スレッドに渡されたターゲット関数 (worker_job) を実行し、APIリクエストが1回のみであること
            target_job = mock_thread_cls.call_args[1].get("target")
            self.assertIsNotNone(target_job)
            target_job()

            # API リクエストが 1回 だけ行われたこと
            self.assertEqual(mock_proc.call_count, 1, "APIリクエストは二重送信されず1回のみ実行されること")

        # 3. 送信成功後の音声削除が二重送信によって誤動作しないこと
        mock_result = {"success": True, "text": "## SOAP テスト下書き", "finish_reason": "STOP"}
        self.app._on_transmission_finished(
            result=mock_result, target_path=wav_click, send_mode="normal", is_external=False
        )

        # ファイルは正常に1回削除され、残存していないこと
        self.assertFalse(os.path.exists(wav_click), "送信完了後に元ファイルが正常に削除されること")
        self.assertFalse(self.app.is_sending, "送信完了後に is_sending が False に戻ること")

    def test_13_locked_internal_audio_forbids_ffmpeg_and_preserves_audio(self):
        """F-08関連: 内部録音WAVが他プロセス等でロックされている場合、FFmpegフォールバックを禁止し原音を保全"""
        orig_open = open
        for env in ("TEST", "PRODUCTION"):
            wav_path = self._create_wav(f"20261019_110000-20261019_110005_{env}_locked.wav", 1.0, env=env, sign=True)
            self.assertTrue(os.path.exists(wav_path))

            mock_client = MagicMock()
            processor = AudioProcessor(mock_client)

            def mock_open_locked(file_to_open, *args, **kwargs):
                if str(file_to_open) == str(wav_path):
                    raise PermissionError("Simulated file lock by external player")
                return orig_open(file_to_open, *args, **kwargs)

            with patch("subprocess.run") as mock_subprocess, \
                 patch("builtins.open", side_effect=mock_open_locked):
                # 内部録音として処理実行 (is_external=False)
                res = processor.process_audio(
                    wav_path,
                    prompt_text="Test prompt",
                    is_external=False,
                    validator=self.app.validator,
                    user_consented=True,
                    current_env=env,
                )

                # 1. 処理は安全に失敗として復帰すること
                self.assertFalse(res.get("success"), f"{env} ロック時、処理は失敗として復帰すること")
                self.assertIn("アクセス拒否", res.get("message", ""))

                # 2. FFmpeg (subprocess.run) は絶対に起動されないこと
                mock_subprocess.assert_not_called()

                # 3. AIクライアント呼び出しも行われないこと
                mock_client.client.models.generate_content.assert_not_called()

                # 4. 原音ファイルが削除・改変されず安全に保持されていること
                self.assertTrue(os.path.exists(wav_path), f"{env} 元音声ファイルはディスク上に保全されること")

    def test_14_corrupted_internal_audio_forbids_ffmpeg_and_preserves_audio(self):
        """F-08関連: 内部録音WAVが破損・不正形式の場合、FFmpegフォールバックを禁止し原音を保全"""
        bad_wav = os.path.join(self.records_dir, "20261019_111000-20261019_111005_TEST_corrupt.wav")
        with open(bad_wav, "wb") as f:
            f.write(b"CORRUPTED_NOT_A_VALID_RIFF_WAV_HEADER_DATA")

        mock_client = MagicMock()
        processor = AudioProcessor(mock_client)

        with patch("subprocess.run") as mock_subprocess:
            res = processor.process_audio(
                bad_wav,
                prompt_text="Test prompt",
                is_external=False,
                validator=self.app.validator,
                user_consented=True,
                current_env="TEST",
            )

            # 1. 処理は破損エラーとして失敗すること
            self.assertFalse(res.get("success"))
            self.assertIn("破損", res.get("message", ""))

            # 2. 内部録音破損に対して FFmpeg は起動されないこと
            mock_subprocess.assert_not_called()

            # 3. 原音は保持されること
            self.assertTrue(os.path.exists(bad_wav))

    def test_15_external_audio_ffmpeg_handling_isolated(self):
        """外部音声の処理: ロック時はFFmpeg禁止、非標準形式かつアクセス可能な場合のみFFmpegを試行"""
        orig_open = open
        ext_dir = tempfile.mkdtemp(prefix="mesa_ext_test_")
        try:
            # A. 外部音声がロックされている場合 -> FFmpegに渡さず即座にエラー
            locked_ext = os.path.join(ext_dir, "external_locked.mp3")
            with open(locked_ext, "wb") as f:
                f.write(b"dummy mp3 data")

            mock_client = MagicMock()
            processor = AudioProcessor(mock_client)

            def mock_open_locked_ext(file_to_open, *args, **kwargs):
                if str(file_to_open) == str(locked_ext):
                    raise PermissionError("Locked external file")
                return orig_open(file_to_open, *args, **kwargs)

            with patch("subprocess.run") as mock_subprocess, \
                 patch("builtins.open", side_effect=mock_open_locked_ext):
                res = processor.process_audio(
                    locked_ext,
                    prompt_text="Test",
                    is_external=True,
                    validator=self.app.validator,
                    user_consented=True,
                    current_env="TEST",
                )
                self.assertFalse(res.get("success"))
                self.assertIn("アクセス拒否", res.get("message", ""))
                mock_subprocess.assert_not_called()

            # B. 外部音声が非PCM形式でアクセス可能かつFFmpegが存在する場合 -> FFmpegを呼び出す
            non_pcm_ext = os.path.join(ext_dir, "external_audio.mp3")
            with open(non_pcm_ext, "wb") as f:
                f.write(b"valid_accessible_mp3_data")

            temp_conv_wav = self._create_wav("temp_conv.wav", 0.5)

            with patch.object(processor, "_convert_to_pcm_wav_if_needed", return_value=(temp_conv_wav, True)) as mock_conv, \
                 patch("audio_processor.encode_wav_to_opus_safe") as mock_encode, \
                 patch("audio_processor.validate_audio_transmission_size", return_value=(True, "", 100)), \
                 patch("os.path.getsize", return_value=100), \
                 patch("builtins.open", MagicMock()):
                mock_client.profile.model = "gemini-2.5-flash"
                mock_client.client.models.generate_content.return_value = MagicMock(text="SOAP from external", candidates=[MagicMock(finish_reason="STOP")])

                res = processor.process_audio(
                    non_pcm_ext,
                    prompt_text="Test",
                    is_external=True,
                    validator=self.app.validator,
                    user_consented=True,
                    current_env="TEST",
                )
                mock_conv.assert_called_once_with(non_pcm_ext, is_external=True)

        finally:
            shutil.rmtree(ext_dir, ignore_errors=True)

    def test_16_transmission_progress_stages_and_status_display_update(self):
        """ステータス表示のフェーズ分割（圧縮中 -> クラウドAI待機中 -> 完了）とTkinterスレッド安全性の検証"""
        wav_prog = self._create_wav("20261019_112000-20261019_112005_TEST_progress.wav", 1.0, sign=True)
        self.app.refresh_records_list()

        recorded_stages = []
        def mock_progress_cb(stage, msg):
            recorded_stages.append((stage, msg))

        mock_client = MagicMock()
        mock_client.profile.model = "gemini-2.5-flash"
        mock_client.client.models.generate_content.return_value = MagicMock(text="## 診察記録下書き", candidates=[MagicMock(finish_reason="STOP")])
        processor = AudioProcessor(mock_client)

        res = processor.process_audio(
            wav_prog,
            prompt_text="SOAP指示",
            is_external=False,
            progress_callback=mock_progress_cb,
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertTrue(res.get("success"))

        # progress_callback に順次ステージが通知されたこと
        stages_only = [s[0] for s in recorded_stages]
        self.assertIn("compressing", stages_only, "圧縮フェーズが通知されること")
        self.assertIn("cloud_waiting", stages_only, "クラウドAI待機フェーズが通知されること")
        self.assertIn("completed", stages_only, "完了フェーズが通知されること")

        # GUI メインスレッドポーリングキュー (self.transmission_queue) の動作検証
        self.app.is_sending = True
        self.app.is_cancelling = False

        # キューに PROGRESS を投入して _poll_transmission_queue を実行
        self.app.transmission_queue.put(("PROGRESS", "cloud_waiting", "クラウドAIへ送信・推論待機中..."))
        self.app._poll_transmission_queue()
        self.assertEqual(self.app.status_label.cget("text"), "クラウドAIへ送信・推論待機中...")

        # FINISHED を投入して _poll_transmission_queue を実行
        mock_result = {"success": True, "text": "## 完了SOAP", "finish_reason": "STOP"}
        self.app.transmission_queue.put(("FINISHED", mock_result, wav_prog, "normal", False, "TEST"))
        self.app._poll_transmission_queue()
        self.assertFalse(self.app.is_sending)
        self.assertIn("自動削除しました", self.app.status_label.cget("text"))
        self.assertFalse(os.path.exists(wav_prog), "正常終了時に元WAVが自動削除されること")

    def test_17_vertex_ai_in_test_environment_header_and_buttons(self):
        """TEST環境でVertex AIプロファイルをアクティブにした際のヘッダー表示とボタン活性化の検証"""
        from ai_client import Profile
        test_vertex_profile = Profile(
            id="test_vtx",
            name="Vertex AI 実験",
            environment="TEST",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="my-gcp-project",
            is_active=True,
            api_verification_status="verified",
        )

        self.app.update_header(test_vertex_profile)

        # 1. 環境が TEST であること
        self.assertEqual(self.app.current_env, "TEST")

        # 2. ヘッダーに「プロバイダー: Vertex AI」および「リージョン: asia-northeast1」が表示されること
        header_text = self.app.lbl_header_info.cget("text")
        self.assertIn("プロバイダー: Vertex AI", header_text, "TEST環境でもVertex AIがプロバイダーとして表示されること")
        self.assertIn("リージョン: asia-northeast1", header_text, "リージョンが表示されること")
        self.assertNotIn("Google AI Studio", header_text, "誤ったプロバイダー名が表示されないこと")

        # 3. TEST環境限定ボタン（音声を残して送信、外部音声送信）が表示され有効（normal）であること
        self.assertEqual(self.app.btn_test_send_keep.cget("state"), "normal", "音声を残して送信が有効であること")
        self.assertEqual(self.app.btn_send_external.cget("state"), "normal", "外部音声送信が有効であること")

    def test_18_prod_audio_blocked_in_test_environment_on_send_and_thread(self):
        """TEST環境においてPROD録音音声の送信が厳格に拒否・ブロックされることの検証"""
        from ai_client import Profile
        test_profile = Profile(
            id="test_ai_studio",
            name="AI Studio TEST",
            environment="TEST",
            provider="google_ai_studio",
            model="gemini-3.5-flash-lite",
            region="",
            auth_type="api_key",
            credential_ref="cred_test_123",
            project_id="",
            is_active=True,
            api_verification_status="verified",
        )
        self.app.update_header(test_profile)

        # PROD 音声ファイルの生成
        prod_wav = self._create_wav("20261020_120000-20261020_120005_PROD_11223344.wav", 1.0)
        self.app.refresh_records_list()
        self.assertTrue(os.path.exists(prod_wav))

        # 1. リスト選択 -> 通常送信押下 (_on_send_selected) でのブロック検証
        with patch("tkinter.messagebox.showerror") as mock_err, \
             patch.object(self.app.logger, "warning") as mock_warn:
            self.app._on_send_selected(send_mode="normal")

            mock_err.assert_called_once()
            err_title, err_msg = mock_err.call_args[0]
            self.assertEqual(err_title, "送信不可 (環境不一致)")
            self.assertIn("【本番環境】で録音された実患者データ", err_msg)
            self.assertIn("テスト環境への送信は固く禁止されています", err_msg)

            # 監査ログ出力の確認
            warn_calls = [c[0][0] for c in mock_warn.call_args_list]
            self.assertTrue(any("送信拒否 (環境不一致)" in m for m in warn_calls))

        # 2. リスト選択 -> 音声を残して送信 (_on_send_selected) でもブロック検証
        with patch("tkinter.messagebox.showerror") as mock_err:
            self.app._on_send_selected(send_mode="keep_audio")
            mock_err.assert_called_once()
            self.assertEqual(mock_err.call_args[0][0], "送信不可 (環境不一致)")

        # 3. 直接 _start_transmission_thread を呼び出しても事前検証でブロックされること
        with patch("tkinter.messagebox.showerror") as mock_err, \
             patch.object(self.app.logger, "warning") as mock_warn:
            self.app._start_transmission_thread(prod_wav, send_mode="normal", is_external=False)
            mock_err.assert_called_once()
            self.assertEqual(mock_err.call_args[0][0], "送信不可 (環境不一致)")

        # 4. PROD 音声ファイルは一切変更・削除されず100%保持されていること
        self.assertTrue(os.path.exists(prod_wav), "PROD音声ファイルは保護されていること")
        self.assertFalse(self.app.is_sending, "送信処理が開始されていないこと")

    def test_19_test_audio_and_external_audio_allowed_in_test_vertex_ai(self):
        """TEST環境 + Vertex AI においてTEST内部録音および外部音声の送信が許可されることの検証"""
        from ai_client import Profile
        test_vertex_profile = Profile(
            id="test_vtx",
            name="Vertex AI 実験",
            environment="TEST",
            provider="vertex_ai",
            model="gemini-3.5-flash",
            region="asia-northeast1",
            auth_type="adc",
            credential_ref="",
            project_id="my-gcp-project",
            is_active=True,
            api_verification_status="verified",
        )
        self.app.update_header(test_vertex_profile)

        # 1. TEST 内部録音の送信許可
        test_wav = self._create_wav("20261020_120100-20261020_120105_TEST_55667788.wav", 1.0)
        self.app.refresh_records_list()

        with patch.object(self.app, "_start_transmission_thread") as mock_start:
            self.app._on_send_selected(send_mode="keep_audio")
            mock_start.assert_called_once()
            _, kwargs = mock_start.call_args
            self.assertEqual(kwargs.get("send_mode"), "keep_audio")
            self.assertFalse(kwargs.get("is_external"))

        # 2. 外部音声ファイルの送信許可
        ext_path = os.path.join(self.test_dir, "test_external_voice.wav")
        with wave.open(ext_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 8000)

        with patch("tkinter.filedialog.askopenfilename", return_value=ext_path), \
             patch.object(self.app, "_start_transmission_thread") as mock_start:
            self.app._on_send_external()
            mock_start.assert_called_once()
            _, kwargs = mock_start.call_args
            self.assertEqual(kwargs.get("send_mode"), "external")
            self.assertTrue(kwargs.get("is_external"))

    def test_20_process_audio_with_provenance_validator_success_and_denial(self):
        """AudioProcessor.process_audio に validator を渡した際の正常系およびポリシー拒否の検証"""
        from audio_provenance_validator import AudioProvenanceValidator
        from safe_wave_writer import SafeWaveWriter

        dummy_key = b"\x01" * 32
        dummy_key_id = b"\x02" * 8
        validator = AudioProvenanceValidator(dummy_key, dummy_key_id)

        # 1. 署名付き TEST 音声ファイルの生成
        test_wav_path = os.path.join(self.records_dir, "20261023_100000-20261023_100005_TEST_11223344.wav")
        writer = SafeWaveWriter(test_wav_path, channels=1, samplerate=16000, sampwidth=2)
        writer.write_frames(b"\x00\x00" * 8000)
        writer.close(env="TEST", key_info={"hmac_key": dummy_key, "key_id": dummy_key_id})

        # Mock AI Client
        class DummyAIClient:
            def __init__(self):
                self.profile = type('Profile', (), {'model': 'gemini-3.5-flash-lite'})()
                self.client = type('Client', (), {
                    'models': type('Models', (), {
                        'generate_content': lambda *a, **k: type('Resp', (), {'text': '## S\n正常カルテ下書き', 'candidates': [type('Cand', (), {'finish_reason': 'STOP'})()]})()
                    })()
                })()

        proc = AudioProcessor(DummyAIClient())

        # 2. TEST環境でTEST音声を送信 -> 正常完了（unpack エラーが発生しないこと）
        res_test = proc.process_audio(
            test_wav_path,
            prompt_text="テストプロンプト",
            validator=validator,
            current_env="TEST",
        )
        self.assertTrue(res_test.get("success"), f"TEST送信が失敗しました: {res_test.get('detail')}")
        self.assertEqual(res_test.get("text"), "## S\n正常カルテ下書き")
        self.assertTrue(os.path.exists(test_wav_path), "元音声ファイルは保護されること")

        # 3. PRODUCTION環境でTEST音声を送信 -> 出自検証により拒否されること
        res_prod = proc.process_audio(
            test_wav_path,
            prompt_text="テストプロンプト",
            validator=validator,
            current_env="PRODUCTION",
        )
        self.assertFalse(res_prod.get("success"), "PROD環境でのTEST音声送信は拒否されるべきです")
        self.assertIn("音声出自検証により送信が拒否されました", res_prod.get("message", ""))
        self.assertTrue(res_prod.get("source_retained"))
        self.assertTrue(os.path.exists(test_wav_path), "元音声ファイルは保護されること")



    # =========================================================================
    # B04: AI応答完了判定および音声ファイル削除制御の網羅的検証テスト
    # =========================================================================

    def test_b04_whitelist_helper_exhaustive_matrix(self):
        """B04: is_audio_deletion_permitted ホワイトリストの全パターン判定検証"""
        from main import is_audio_deletion_permitted

        # 許可される2パターンのみ True
        self.assertTrue(is_audio_deletion_permitted("PRODUCTION", "normal", False))
        self.assertTrue(is_audio_deletion_permitted("TEST", "normal", False))

        # 保持・禁止パターン
        self.assertFalse(is_audio_deletion_permitted("TEST", "keep_audio", False))
        self.assertFalse(is_audio_deletion_permitted("TEST", "external", True))
        self.assertFalse(is_audio_deletion_permitted("TEST", "normal", True))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "keep_audio", False))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "normal", True))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "external", True))

        # 未知の値・欠損・型違い
        self.assertFalse(is_audio_deletion_permitted(None, "normal", False))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", None, False))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "normal", None))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "normal", "False"))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "normal", 0))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "normal", 1))
        self.assertFalse(is_audio_deletion_permitted("UNKNOWN", "normal", False))
        self.assertFalse(is_audio_deletion_permitted("STAGING", "normal", False))
        self.assertFalse(is_audio_deletion_permitted("production", "normal", False))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "NORMAL", False))
        self.assertFalse(is_audio_deletion_permitted("PRODUCTION", "keep", False))

    def test_b04_case_01_prod_normal_internal_stop_deletes_audio(self):
        """B04-01: PRODUCTION・normal・内部録音・STOP・非空テキスト・GUI挿入成功 → 削除される"""
        self.app.current_env = "PRODUCTION"
        self.app.update_header()
        wav = self._create_wav("20261102_100100-20261102_100105_PROD_b04c0101.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n主訴: 頭痛\n## O\n所見: 異常なし"}
        self.app._on_transmission_finished(
            result=res, target_path=wav, send_mode="normal", is_external=False
        )

        self.assertFalse(os.path.exists(wav), "PROD正常送信成功時は元音声ファイルが削除されること")
        self.assertIn("主訴: 頭痛", self.app.text_result.get("1.0", "end"))

    def test_b04_case_02_test_normal_internal_stop_deletes_audio(self):
        """B04-02: TEST・normal・内部録音・STOP・非空テキスト・GUI挿入成功 → 削除される"""
        self.app.current_env = "TEST"
        self.app.update_header()
        wav = self._create_wav("20261102_100200-20261102_100205_TEST_b04c0202.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n主訴: 咳\n## O\n所見: 咽頭発赤"}
        self.app._on_transmission_finished(
            result=res, target_path=wav, send_mode="normal", is_external=False
        )

        self.assertFalse(os.path.exists(wav), "TEST正常送信成功時は元音声ファイルが削除されること")
        self.assertIn("主訴: 咳", self.app.text_result.get("1.0", "end"))

    def test_b04_case_03_test_keep_audio_retains_audio(self):
        """B04-03: TEST・keep_audio・STOP・非空テキスト・GUI挿入成功 → 保持される"""
        self.app.current_env = "TEST"
        self.app.update_header()
        wav = self._create_wav("20261102_100300-20261102_100305_TEST_b04c0303.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n検証用下書き"}
        self.app._on_transmission_finished(
            result=res, target_path=wav, send_mode="keep_audio", is_external=False
        )

        self.assertTrue(os.path.exists(wav), "keep_audio設定時は元音声ファイルが保持されること")
        self.assertIn("検証用下書き", self.app.text_result.get("1.0", "end"))

    def test_b04_case_04_test_external_audio_retains_audio(self):
        """B04-04: TEST・外部ファイル送信・STOP・非空テキスト・GUI挿入成功 → 保持される"""
        self.app.current_env = "TEST"
        self.app.update_header()
        ext_wav = os.path.join(self.test_dir, "external_test_b04_audio.wav")
        with wave.open(ext_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 4000)
        self.assertTrue(os.path.exists(ext_wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n外部音声カルテ"}
        self.app._on_transmission_finished(
            result=res, target_path=ext_wav, send_mode="external", is_external=True
        )

        self.assertTrue(os.path.exists(ext_wav), "外部音声は絶対に削除されず保持されること")
        self.assertIn("外部音声カルテ", self.app.text_result.get("1.0", "end"))

    def test_b04_cases_05_to_08_ai_abnormal_finish_reasons_retain_audio(self):
        """B04-05〜08: MAX_TOKENS, SAFETY, RECITATION, OTHER/未知値 → 保持される"""
        abnormal_reasons = ["MAX_TOKENS", "SAFETY", "RECITATION", "OTHER", "BLOCKLIST", "STOP_TRUNCATED", "stop"]
        for idx, reason in enumerate(abnormal_reasons):
            wav = self._create_wav(f"20261102_100500-20261102_100505_PROD_abn{idx:02d}.wav", 1.0)
            self.assertTrue(os.path.exists(wav))

            res = {
                "success": True,
                "finish_reason": reason,
                "text": f"## 不完全なテキスト（理由: {reason}）",
            }
            with patch("ctk_messagebox.show_error") as mock_err:
                self.app._on_transmission_finished(
                    result=res, target_path=wav, send_mode="normal", is_external=False
                )
                mock_err.assert_called_once()

            self.assertTrue(os.path.exists(wav), f"{reason} では元音声が確実に保持されること")

    def test_b04_case_09_finish_reason_missing_or_none_retains_audio(self):
        """B04-09: finish_reason 欠損または None → 保持される"""
        for fr in (None, ""):
            wav = self._create_wav("20261102_100900-20261102_100905_PROD_frnone.wav", 1.0)
            self.assertTrue(os.path.exists(wav))

            res = {"success": True, "finish_reason": fr, "text": "## テキスト"}
            with patch("ctk_messagebox.show_error") as mock_err:
                self.app._on_transmission_finished(
                    result=res, target_path=wav, send_mode="normal", is_external=False
                )
                mock_err.assert_called_once()

            self.assertTrue(os.path.exists(wav), "finish_reason 欠損・None 時は保持されること")

    def test_b04_case_10_empty_text_or_whitespace_retains_audio(self):
        """B04-10: 空テキストまたは空白のみ → 保持される"""
        for empty_val in ("", "   ", "\n\t\n"):
            wav = self._create_wav("20261102_101000-20261102_101005_PROD_empty.wav", 1.0)
            self.assertTrue(os.path.exists(wav))

            res = {"success": True, "finish_reason": "STOP", "text": empty_val}
            self.app._on_transmission_finished(
                result=res, target_path=wav, send_mode="normal", is_external=False
            )

            self.assertTrue(os.path.exists(wav), "空テキスト時は元音声が保持されること")

    def test_b04_case_11_api_exception_timeout_retains_audio(self):
        """B04-11: API例外、ネットワークエラー、タイムアウト時 → 保持される"""
        wav = self._create_wav("20261102_101100-20261102_101105_PROD_timeout.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        err_res = {
            "success": False,
            "finish_reason": None,
            "text": "",
            "message": "AI通信タイムアウト (504 Gateway Timeout)",
            "detail": "リクエストがタイムアウトしました。",
        }
        with patch("ctk_messagebox.show_error") as mock_err:
            self.app._on_transmission_finished(
                result=err_res, target_path=wav, send_mode="normal", is_external=False
            )
            mock_err.assert_called_once()

        self.assertTrue(os.path.exists(wav), "API例外・タイムアウト時は元音声が保持されること")

    def test_b04_case_12_gui_insert_failure_preserves_audio(self):
        """B04-12: GUIへのSOAP挿入時に例外発生 → 保持される"""
        self.app.current_env = "PRODUCTION"
        self.app.update_header()
        wav = self._create_wav("20261102_101200-20261102_101205_PROD_gui_err.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## 正常SOAPテキスト"}

        with patch.object(self.app.text_result, "insert", side_effect=RuntimeError("GUI Widget crashed")), \
             patch("ctk_messagebox.show_error") as mock_err:
            self.app._on_transmission_finished(
                result=res, target_path=wav, send_mode="normal", is_external=False
            )
            mock_err.assert_called_once()
            err_title, err_body = mock_err.call_args[0]
            self.assertEqual(err_title, "SOAP表示エラー")

        self.assertTrue(os.path.exists(wav), "GUI挿入失敗時は絶対に元音声を削除せず保持すること")

    def test_b04_case_13_missing_or_unknown_env_mode_preserves_audio(self):
        """B04-13: 削除許可判定に必要な環境・モード等が欠損または未知の値 → 保持される"""
        unknown_combinations = [
            (None, "normal", False),
            ("PRODUCTION", None, False),
            ("PRODUCTION", "normal", None),
            ("UNKNOWN_ENV", "normal", False),
            ("PRODUCTION", "fast_mode", False),
            ("DEV", "normal", False),
        ]
        for env_val, mode_val, ext_val in unknown_combinations:
            wav = self._create_wav("20261102_101300-20261102_101305_PROD_unk.wav", 1.0)
            self.assertTrue(os.path.exists(wav))

            res = {"success": True, "finish_reason": "STOP", "text": "## 正常SOAP"}
            self.app._on_transmission_finished(
                result=res,
                snapshot_target_path=wav,
                snapshot_send_mode=mode_val,
                snapshot_is_external=ext_val,
                snapshot_env=env_val,
            )

            self.assertTrue(os.path.exists(wav), f"環境={env_val}, モード={mode_val}, 外部={ext_val} では保持されること")

    def test_b04_case_14_deletion_failure_retains_soap_and_audio_and_warns(self):
        """B04-14: GUI挿入成功後のファイル削除自体が失敗 → SOAP表示維持、音声保持、警告表示"""
        self.app.current_env = "PRODUCTION"
        self.app.update_header()
        wav = self._create_wav("20261102_101400-20261102_101405_PROD_delfail.wav", 1.0)
        self.assertTrue(os.path.exists(wav))

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n削除失敗テストカルテ"}

        with patch("os.remove", side_effect=PermissionError("File locked by AV software")), \
             patch("ctk_messagebox.show_warning") as mock_warn:
            self.app._on_transmission_finished(
                result=res, target_path=wav, send_mode="normal", is_external=False
            )
            mock_warn.assert_called_once()
            self.assertIn("自動削除の失敗", mock_warn.call_args[0][0])

        self.assertTrue(os.path.exists(wav), "削除失敗時は元音声ファイルがディスク上に保持されること")
        self.assertIn("削除失敗テストカルテ", self.app.text_result.get("1.0", "end"), "SOAP表示は維持されること")
        self.assertTrue(self.app.has_unsaved_soap)

    def test_b04_audio_processor_finish_reason_enforcement(self):
        """B04: AudioProcessor.process_audio における finish_reason 判定の直接検証"""
        wav = self._create_wav("20261102_101500-20261102_101505_TEST_procfr.wav", 1.0, sign=True)

        # A. 正常: STOP かつ 非空テキスト -> success=True, finish_reason="STOP"
        mock_client = MagicMock()
        mock_client.profile.model = "gemini-3.5-flash-lite"
        mock_cand = MagicMock()
        mock_cand.finish_reason = "STOP"
        mock_client.client.models.generate_content.return_value = MagicMock(
            text="## 診察記録下書き", candidates=[mock_cand]
        )
        proc = AudioProcessor(mock_client)
        res_ok = proc.process_audio(
            wav,
            prompt_text="SOAP指示",
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertTrue(res_ok.get("success"))
        self.assertEqual(res_ok.get("finish_reason"), "STOP")
        self.assertEqual(res_ok.get("text"), "## 診察記録下書き")

        # B. 異常: MAX_TOKENS -> success=False, text="", finish_reason="MAX_TOKENS"
        mock_cand_max = MagicMock()
        mock_cand_max.finish_reason = "MAX_TOKENS"
        mock_client.client.models.generate_content.return_value = MagicMock(
            text="## 中断された下書き...", candidates=[mock_cand_max]
        )
        res_max = proc.process_audio(
            wav,
            prompt_text="SOAP指示",
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertFalse(res_max.get("success"))
        self.assertEqual(res_max.get("finish_reason"), "MAX_TOKENS")
        self.assertEqual(res_max.get("text"), "")
        self.assertTrue(res_max.get("source_retained"))

        # C. 異常: candidates が空 -> success=False, text="", finish_reason=None
        mock_client.client.models.generate_content.return_value = MagicMock(
            text="", candidates=[]
        )
        res_no_cand = proc.process_audio(
            wav,
            prompt_text="SOAP指示",
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertFalse(res_no_cand.get("success"))
        self.assertIsNone(res_no_cand.get("finish_reason"))
        self.assertEqual(res_no_cand.get("text"), "")
        self.assertTrue(res_no_cand.get("source_retained"))

        # D. 異常: STOP だがテキストが空 -> success=False, text=""
        mock_client.client.models.generate_content.return_value = MagicMock(
            text="   \n  ", candidates=[mock_cand]
        )
        res_empty = proc.process_audio(
            wav,
            prompt_text="SOAP指示",
            validator=self.app.validator,
            user_consented=True,
            current_env="TEST",
        )
        self.assertFalse(res_empty.get("success"))
        self.assertEqual(res_empty.get("text"), "")
        self.assertTrue(res_empty.get("source_retained"))

    def test_b04_m01_normal_transmission_refreshes_records_list(self):
        """M01: 通常送信成功時に元WAV削除後、refresh_records_listにより一覧から行が消え、別録音とマップが整合すること"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_a = self._create_wav("20261102_120000-20261102_120005_TEST_m01wava.wav", 1.0)
        wav_b = self._create_wav("20261102_120100-20261102_120105_TEST_m01wavb.wav", 1.0)
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 2)

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n主訴A\n## O\n所見A"}
        self.app._on_transmission_finished(
            result=res, target_path=wav_a, send_mode="normal", is_external=False, snapshot_env="TEST"
        )

        # 1. 送信元ファイルが削除され、未送信ファイルは保持されること
        self.assertFalse(os.path.exists(wav_a), "WAV_Aは削除されること")
        self.assertTrue(os.path.exists(wav_b), "WAV_Bは保持されること")

        # 2. 一覧が再走査され、WAV_Aが消え、WAV_Bのみが残ること
        self.assertEqual(self.app.listbox.size(), 1, "Listbox項目数が1に減少すること")
        remaining_entry = self.app.listbox.get(0)
        remaining_path = self.app._extract_filepath_from_entry(remaining_entry)
        self.assertEqual(
            os.path.normcase(os.path.abspath(remaining_path)),
            os.path.normcase(os.path.abspath(wav_b)),
            "残った一覧項目がWAV_Bに対応していること"
        )

        # 3. _record_map が実ファイルと整合していること
        norm_values = [os.path.normcase(os.path.abspath(p)) for p in self.app._record_map.values()]
        self.assertNotIn(os.path.normcase(os.path.abspath(wav_a)), norm_values)
        self.assertIn(os.path.normcase(os.path.abspath(wav_b)), norm_values)

    def test_b04_m02_keep_audio_does_not_call_rescan_and_preserves_listbox(self):
        """M02: keep_audio送信時はrefresh_records_listが呼ばれず、元ファイルと一覧が保持されること"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_k = self._create_wav("20261102_120200-20261102_120205_TEST_m02keep.wav", 1.0)
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n保持テストカルテ"}
        with patch.object(self.app, "refresh_records_list", wraps=self.app.refresh_records_list) as mock_refresh:
            self.app._on_transmission_finished(
                result=res, target_path=wav_k, send_mode="keep_audio", is_external=False, snapshot_env="TEST"
            )
            mock_refresh.assert_not_called()

        self.assertTrue(os.path.exists(wav_k))
        self.assertEqual(self.app.listbox.size(), 1)

    def test_b04_m03_external_audio_does_not_call_rescan_and_preserves_listbox(self):
        """M03: 外部音声送信時はrefresh_records_listが呼ばれず、内部一覧と外部原本が保持されること"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_int = self._create_wav("20261102_120300-20261102_120305_TEST_m03int.wav", 1.0)
        ext_wav = os.path.join(self.test_dir, "external_m03_test.wav")
        with wave.open(ext_wav, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 3200)

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n外部カルテ"}
        with patch.object(self.app, "refresh_records_list", wraps=self.app.refresh_records_list) as mock_refresh:
            self.app._on_transmission_finished(
                result=res, target_path=ext_wav, send_mode="normal", is_external=True, snapshot_env="TEST"
            )
            mock_refresh.assert_not_called()

        self.assertTrue(os.path.exists(ext_wav))
        self.assertTrue(os.path.exists(wav_int))
        self.assertEqual(self.app.listbox.size(), 1)

    def test_b04_m04_abnormal_cases_do_not_call_rescan_and_preserve_listbox(self):
        """M04: 異常系（finish_reason異常・削除失敗）では再走査が呼ばれず、ファイルと一覧が保持されること"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_err = self._create_wav("20261102_120400-20261102_120405_TEST_m04err.wav", 1.0)
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)

        # 1. finish_reason == "MAX_TOKENS" -> 再走査なし、保持
        res_fail = {"success": True, "finish_reason": "MAX_TOKENS", "text": "中断テキスト"}
        with patch.object(self.app, "refresh_records_list", wraps=self.app.refresh_records_list) as mock_refresh, \
             patch("ctk_messagebox.show_error"):
            self.app._on_transmission_finished(
                result=res_fail, target_path=wav_err, send_mode="normal", is_external=False, snapshot_env="TEST"
            )
            mock_refresh.assert_not_called()
        self.assertTrue(os.path.exists(wav_err))
        self.assertEqual(self.app.listbox.size(), 1)

        # 2. 削除失敗（ファイルロック等） -> 再走査なし、保持
        res_ok = {"success": True, "finish_reason": "STOP", "text": "正常テキスト"}
        with patch("os.remove", side_effect=PermissionError("Locked")), \
             patch.object(self.app, "refresh_records_list", wraps=self.app.refresh_records_list) as mock_refresh, \
             patch("ctk_messagebox.show_warning"):
            self.app._on_transmission_finished(
                result=res_ok, target_path=wav_err, send_mode="normal", is_external=False, snapshot_env="TEST"
            )
            mock_refresh.assert_not_called()
        self.assertTrue(os.path.exists(wav_err))
        self.assertEqual(self.app.listbox.size(), 1)

    def test_b04_m05_rescan_failure_handles_exception_safely(self):
        """M05: refresh_records_list例外時も、WAV削除成功・SOAP表示・安全な警告ステータスが維持されること"""
        self.app.current_env = "TEST"
        self.app.update_header()

        wav_del = self._create_wav("20261102_120500-20261102_120505_TEST_m05del.wav", 1.0)
        self.app.refresh_records_list()

        res = {"success": True, "finish_reason": "STOP", "text": "## S\n安全復旧カルテ"}
        with patch.object(self.app, "refresh_records_list", side_effect=RuntimeError("Disk I/O error on rescan")), \
             patch.object(self.app.logger, "warning") as mock_log_warn:
            self.app._on_transmission_finished(
                result=res, target_path=wav_del, send_mode="normal", is_external=False, snapshot_env="TEST"
            )
            mock_log_warn.assert_called()
            log_messages = [call[0][0] for call in mock_log_warn.call_args_list]
            self.assertTrue(any("録音一覧の再同期に失敗" in m for m in log_messages))

        # ファイルは削除成功
        self.assertFalse(os.path.exists(wav_del))
        # SOAP表示は安全に維持
        self.assertIn("安全復旧カルテ", self.app.text_result.get("1.0", "end"))
        self.assertTrue(self.app.has_unsaved_soap)
        # ステータスバーに一覧再同期失敗の警告が表示されていること
        self.assertIn("一覧の再同期に失敗しました", self.app.status_label.cget("text"))

class TestB05ManualDeletionConfirmation(unittest.TestCase):
    """MeSA Phase 2: ISSUE-B05 手動録音削除時の確認ダイアログ導入検証"""

    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.mkdtemp(prefix="mesa_b05_test_")
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        os.environ["MESA_RECORDS_DIR"] = cls.records_dir

        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        for f in os.listdir(self.records_dir):
            try:
                os.remove(os.path.join(self.records_dir, f))
            except Exception:
                pass
        self.app.listbox.delete(0, "end")
        self.app.selected_record = None
        self.app.is_playing = False
        if hasattr(self.app, "_record_map"):
            self.app._record_map.clear()

    def _create_wav_with_meta(self, filename: str, content: bytes = b"RIFF....WAVEfmt ....data....") -> tuple[str, str]:
        wav_path = os.path.join(self.records_dir, filename)
        with open(wav_path, "wb") as f:
            f.write(content)
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("mock_meta_content")
        return wav_path, meta_path

    def test_b05_01_confirm_delete_removes_wav_and_meta_and_listbox(self):
        """B05-01: 確認ダイアログで「削除する」(True)を選択 -> ダイアログ1回表示、情報提示、WAV/.meta削除、一覧除去"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0501.wav")
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.app.listbox.selection_set(0)
        selected_text = self.app.listbox.get(0)

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask:
            self.app._on_delete_selected()
            mock_ask.assert_called_once()
            args, kwargs = mock_ask.call_args
            self.assertEqual(kwargs.get("title"), "録音ファイルの削除確認")
            self.assertIn(selected_text, kwargs.get("message", ""))
            self.assertEqual(kwargs.get("yes_text"), "削除する")
            self.assertEqual(kwargs.get("no_text"), "キャンセル")

        self.assertFalse(os.path.exists(wav_path))
        self.assertFalse(os.path.exists(meta_path))
        self.assertEqual(self.app.listbox.size(), 0)
        self.assertIn("削除完了", self.app.status_label.cget("text"))

    def test_b05_02_cancel_delete_preserves_all_files_and_listbox(self):
        """B05-02: 確認ダイアログで「キャンセル」(False)を選択 -> WAV/.meta保持、一覧保持、os.remove不呼出"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0502.wav")
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.app.listbox.selection_set(0)

        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask,              patch("os.remove") as mock_remove:
            self.app._on_delete_selected()
            mock_ask.assert_called_once()
            mock_remove.assert_not_called()

        self.assertTrue(os.path.exists(wav_path))
        self.assertTrue(os.path.exists(meta_path))
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertIn("キャンセル", self.app.status_label.cget("text"))

    def test_b05_03_close_dialog_with_x_treated_as_cancel(self):
        """B05-03: ダイアログの×ボタンで閉じた場合(False返却) -> キャンセル扱い、WAV/.meta/一覧保持、os.remove不呼出"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0503.wav")
        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)

        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask,              patch("os.remove") as mock_remove:
            self.app._on_delete_selected()
            mock_ask.assert_called_once()
            mock_remove.assert_not_called()

        self.assertTrue(os.path.exists(wav_path))
        self.assertTrue(os.path.exists(meta_path))
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertIn("キャンセル", self.app.status_label.cget("text"))

    def test_b05_04_no_selection_does_not_show_dialog_or_delete(self):
        """B05-04: 録音一覧で未選択の場合 -> ダイアログ不表示、削除不実行、例外なし"""
        self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0504.wav")
        self.app.refresh_records_list()
        self.app.listbox.selection_clear(0, "end")

        with patch("ctk_messagebox.ask_yes_no") as mock_ask,              patch("os.remove") as mock_remove:
            self.app._on_delete_selected()
            mock_ask.assert_not_called()
            mock_remove.assert_not_called()

    def test_b05_05_orphan_entry_cleans_up_listbox_without_deleting_other_recordings(self):
        """B05-05: 実体ファイルが存在しない孤立行の削除 -> 確認ダイアログ表示後に孤立行のみ除去、他実体ファイルは安全に保護"""
        wav_real, meta_real = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_real01.wav")
        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)

        orphan_entry = "[テスト] 11月2日 13時00分～13時00分　0分10秒 (orphan99)"
        self.app.listbox.insert("end", orphan_entry)
        self.assertEqual(self.app.listbox.size(), 2)

        self.app.listbox.selection_clear(0, "end")
        self.app.listbox.selection_set(1)

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask:
            self.app._on_delete_selected()
            mock_ask.assert_called_once()
            self.assertIn("orphan99", mock_ask.call_args[1].get("message", ""))

        self.assertEqual(self.app.listbox.size(), 1)
        self.assertTrue(os.path.exists(wav_real))
        self.assertTrue(os.path.exists(meta_real))

    def test_b05_06_deletion_failure_keeps_wav_meta_and_listbox(self):
        """B05-06: WAV削除失敗 (ファイルロック・権限エラー) -> WAV/.meta保持、一覧保持、エラー通知"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0506.wav")
        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)

        with patch("ctk_messagebox.ask_yes_no", return_value=True),              patch("os.remove", side_effect=PermissionError("File locked by external player")),              patch("ctk_messagebox.show_error") as mock_err:
            self.app._on_delete_selected()
            mock_err.assert_called_once()

        self.assertTrue(os.path.exists(wav_path))
        self.assertTrue(os.path.exists(meta_path))
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertIn("削除失敗", self.app.status_label.cget("text"))




class TestB06SendingExitBlock(unittest.TestCase):
    """MeSA Phase 2: ISSUE-B06 AI送信処理中のアプリ終了抑止検証"""

    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.mkdtemp(prefix="mesa_b06_test_")
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        os.environ["MESA_RECORDS_DIR"] = cls.records_dir

        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.update()

    @classmethod
    def tearDownClass(cls):
        cls.app.is_sending = False
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        for f in os.listdir(self.records_dir):
            try:
                os.remove(os.path.join(self.records_dir, f))
            except Exception:
                pass
        self.app.listbox.delete(0, "end")
        self.app.selected_record = None
        self.app.is_playing = False
        self.app.is_recording = False
        self.app.is_sending = False
        self.app.is_cancelling = False
        self.app._is_closing = False
        self.app.has_unsaved_soap = False
        self.app.current_env = "TEST"
        if hasattr(self.app, "_record_map"):
            self.app._record_map.clear()

    def _create_wav_with_meta(self, filename: str, content: bytes = b"RIFF....WAVEfmt ....data....") -> tuple[str, str]:
        wav_path = os.path.join(self.records_dir, filename)
        with open(wav_path, "wb") as f:
            f.write(content)
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("mock_meta_content")
        return wav_path, meta_path

    def test_b06_01_test_env_sending_blocks_close(self):
        """B06-01: TEST環境でAI送信中に終了要求(×) -> 案内ダイアログ表示、終了抑止"""
        self.app.is_sending = True
        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            self.app.on_close_requested()
            mock_warn.assert_called_once()
            args, kwargs = mock_warn.call_args
            self.assertEqual(args[0], "送信処理中")
            self.assertIn("現在、AIへの送信処理中です。", args[1])
            self.assertIn("送信を中止する場合は", args[1])
            self.assertFalse(self.app._is_closing)
            mock_finalize.assert_not_called()

    def test_b06_02_prod_env_sending_blocks_close_and_protects_audio(self):
        """B06-02: PROD環境音声存在下でAI送信中に終了要求 -> PROD確認/削除モーダル不表示、元音声保持、終了抑止"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_PROD_12345678.wav")
        self.app.refresh_records_list()
        self.assertEqual(len(self.app.get_remaining_prod_recordings()), 1)
        self.app.is_sending = True

        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch.object(self.app, "_show_prod_exit_cleanup_modal") as mock_prod_modal, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            self.app.on_close_requested()
            mock_warn.assert_called_once()
            mock_prod_modal.assert_not_called()
            mock_finalize.assert_not_called()
            self.assertFalse(self.app._is_closing)
            self.assertTrue(os.path.exists(wav_path))
            self.assertTrue(os.path.exists(meta_path))

    def test_b06_03_sending_takes_precedence_over_unsaved_soap(self):
        """B06-03: 未保存カルテ存在下でも送信中チェックが最優先 -> 未保存ダイアログ不表示、送信中案内表示、終了抑止"""
        self.app.has_unsaved_soap = True
        self.app.is_sending = True

        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch("ctk_messagebox.ask_yes_no") as mock_ask, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            self.app.on_close_requested()
            mock_warn.assert_called_once()
            self.assertEqual(mock_warn.call_args[0][0], "送信処理中")
            mock_ask.assert_not_called()
            mock_finalize.assert_not_called()
            self.assertFalse(self.app._is_closing)

    def test_b06_04_normal_close_proceeds_after_sending_completes(self):
        """B06-04: AI送信完了後 (is_sending=False) -> 送信中案内は出ず、通常終了処理に進む"""
        self.app.is_sending = True
        # 送信結果受信をシミュレート
        mock_result = {
            "success": True,
            "finish_reason": "STOP",
            "text": "S: 良好\nO: 所見なし\nA: 経過観察\nP: 次回1か月後",
            "endpoint": "generativelanguage.googleapis.com",
            "is_mock": True,
        }
        # keep_audio モードで実行して削除を抑止
        self.app._on_transmission_finished(
            result=mock_result,
            snapshot_target_path="dummy.wav",
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        self.assertFalse(self.app.is_sending)

        # 送信完了後は通常の終了要求を受け付ける
        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            # has_unsaved_soap が True になっているので、未保存ダイアログで True を返す
            with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask:
                self.app.on_close_requested()
                mock_warn.assert_not_called()
                mock_ask.assert_called_once()
                mock_finalize.assert_called_once()

    def test_b06_05_cancellation_in_progress_blocks_close_until_finished(self):
        """B06-05: 中止要求中 (is_cancelling=True) は終了抑止、Worker完了後に元音声保持かつ正常終了可能"""
        wav_path, meta_path = self._create_wav_with_meta("20261102_120000-20261102_120005_TEST_b0605.wav")
        self.app.is_sending = True
        self.app.is_cancelling = True

        # 中止処理中の終了要求
        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            self.app.on_close_requested()
            mock_warn.assert_called_once()
            self.assertEqual(mock_warn.call_args[0][0], "送信処理中")
            mock_finalize.assert_not_called()
            self.assertFalse(self.app._is_closing)

        # Workerからキャンセル後の結果が返達される
        self.app._on_transmission_finished(
            result={},
            snapshot_target_path=wav_path,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        # 中止後始末完了確認: is_sending と is_cancelling が False に戻り、元音声は保持される
        self.assertFalse(self.app.is_cancelling)
        self.assertFalse(self.app.is_sending)
        self.assertTrue(os.path.exists(wav_path))
        self.assertTrue(os.path.exists(meta_path))

        # 中止後始末完了後は通常終了が可能
        with patch("ctk_messagebox.show_warning") as mock_warn, \
             patch.object(self.app, "_finalize_and_destroy") as mock_finalize:
            self.app.on_close_requested()
            mock_warn.assert_not_called()
            mock_finalize.assert_called_once()

    def test_b06_06_finalize_and_destroy_safeguard_and_timer_cleanup(self):
        """B06-06: _finalize_and_destroy の直接呼出に対する防護および tx_after_id の解除確認"""
        # 1. is_sending = True の直接呼出防護
        self.app.is_sending = True
        with patch.object(self.app, "destroy") as mock_destroy, \
             patch.object(self.app.logger, "warning") as mock_log_warn:
            self.app._finalize_and_destroy()
            mock_destroy.assert_not_called()
            mock_log_warn.assert_called_once()
            self.assertIn("送信処理中のため", mock_log_warn.call_args[0][0])

        # 2. is_sending = False での正常実行と tx_after_id 解除
        self.app.is_sending = False
        self.app.tx_after_id = 99999
        with patch.object(self.app, "destroy") as mock_destroy, \
             patch.object(self.app, "after_cancel") as mock_after_cancel:
            self.app._finalize_and_destroy()
            mock_destroy.assert_called_once()
            mock_after_cancel.assert_any_call(99999)
            self.assertIsNone(self.app.tx_after_id)




class TestD02CrashRecoveryIdentification(unittest.TestCase):
    """MeSA Phase 2: ISSUE-D02 クラッシュ復旧音声の識別・フェイルセーフ「要確認」表示・送信前確認テスト"""

    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.mkdtemp(prefix="mesa_d02_test_")
        cls.orig_localapp = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = cls.test_dir
        cls.records_dir = os.path.join(cls.test_dir, "records")
        os.makedirs(cls.records_dir, exist_ok=True)
        os.environ["MESA_RECORDS_DIR"] = cls.records_dir

        cls.key_hex = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        cls.key_id_hex = "0123456789abcdef"
        cls.key_info = {"hmac_key": cls.key_hex, "key_id": cls.key_id_hex}

        cls.app = MeSAPrototypeApp(records_dir=cls.records_dir)
        cls.app.active_key = cls.key_hex
        cls.app.active_key_id = cls.key_id_hex
        cls.app.update()

    @classmethod
    def tearDownClass(cls):
        cls.app.is_sending = False
        try:
            cls.app._finalize_and_destroy()
        except Exception:
            pass
        if cls.orig_localapp:
            os.environ["LOCALAPPDATA"] = cls.orig_localapp
        else:
            os.environ.pop("LOCALAPPDATA", None)
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        from audio_provenance_validator import AudioProvenanceValidator
        from key_vault_manager import VaultStatus
        self.app.vault_status = VaultStatus.HEALTHY
        self.app.is_sending = False
        self.app.is_cancelling = False
        self.app.has_unsaved_soap = False
        self.app.current_env = "TEST"
        self.app.active_key = self.key_hex
        self.app.active_key_id = self.key_id_hex
        self.app.validator = AudioProvenanceValidator(active_key=self.key_hex, active_key_id=self.key_id_hex)
        for f in os.listdir(self.records_dir):
            try:
                os.remove(os.path.join(self.records_dir, f))
            except Exception:
                pass
        self.app.refresh_records_list()

    def _create_mesa_wav(self, filename: str, env_str: str = "TEST", pcm_bytes: bytes = b"\x00\x00" * 8000, rec_status=None) -> str:
        """末尾に正規 MESA チャンクが付与された WAV ファイルを生成"""
        wav_path = os.path.join(self.records_dir, filename)
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        if rec_status is None:
            rec_status = RecordingStatus.COMPLETED
        writer = SafeWaveWriter(wav_path)
        writer.write_frames(pcm_bytes)
        writer.close(env=env_str, key_info=self.key_info, rec_status=rec_status)
        return wav_path

    def _create_repaired_wav_without_mesa(self, filename: str, pcm_bytes: bytes = b"\x00\x00" * 8000) -> str:
        """クラッシュ復旧後の未署名WAV（ヘッダ修復のみ、MESAチャンクなし）を生成"""
        import struct
        wav_path = os.path.join(self.records_dir, filename)
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(pcm_bytes),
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
            len(pcm_bytes),
        )
        with open(wav_path, "wb") as f:
            f.write(header + pcm_bytes)
        return wav_path
    def _create_normal_wav(self, filename: str) -> str:
        """正常停止した通常録音（.metaなし、MESAチャンクあり）"""
        return self._create_mesa_wav(filename, env_str="TEST")

    def _create_recovered_meta(self, wav_path: str, uid: str = "d02uid01", env_str: str = "TEST") -> str:
        """有効な復旧セッションメタファイルを生成"""
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        start_iso = "2026-11-03T10:00:00"
        sig_payload = f"MESA_REC_SESSION:{env_str}:{uid}:{start_iso}:{self.key_id_hex}".encode("utf-8")
        key_bytes = bytes.fromhex(self.key_hex)
        sig_hex = hmac.new(key_bytes, sig_payload, hashlib.sha256).hexdigest()
        meta_data = {
            "version": 1,
            "env": env_str,
            "unique_id": uid,
            "start_time": start_iso,
            "key_id": self.key_id_hex,
            "sig": sig_hex,
            "recovered": True,
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta_data, f, ensure_ascii=False, indent=2)
        return meta_path

    def test_d02_01_normal_recording_not_marked_as_recovered(self):
        """D02-01: .meta がない正常録音はライフサイクル NORMAL となり通常表示・通常送信されること"""
        wav_path = self._create_normal_wav("20261103_100000-20261103_100005_TEST_d0201.wav")
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.NORMAL)
        self.assertFalse(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

        disp_str, col = self.app._format_record_item("20261103_100000-20261103_100005_TEST_d0201.wav", "TEST", 5.0, is_recovered=False)
        self.assertNotIn("[要確認]", disp_str)
        self.assertIn("[テスト]", disp_str)

    def test_d02_02_crash_recovered_recording_identified_and_displays_need_check(self):
        """D02-02: 有効な復旧記録は RECOVERED となり「要確認」が表示されること"""
        uid = "d0202uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="TEST")

        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.RECOVERED)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[復旧]"))

    def test_d02_03_corrupt_or_empty_meta_is_unknown_and_displays_need_check(self):
        """D02-03: JSON破損・空ファイルはフェイルセーフで UNKNOWN となり「要確認」が表示されること"""
        uid = "d0203uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"

        # 1. 空ファイル
        with open(meta_path, "w", encoding="utf-8") as f:
            pass
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

        # 2. JSON 構文破損
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("{{corrupt_json: true,")
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

        self.app.refresh_records_list()
        self.assertTrue(self.app.listbox.get(0).startswith("[要確認]"))

    def test_d02_04_missing_recovered_key_is_unknown(self):
        """D02-04: recovered キーが欠落している .meta は UNKNOWN と判定されること"""
        uid = "d0204uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "env": "TEST", "unique_id": uid, "start_time": "2026-11-03T10:00:00", "key_id": self.key_id_hex, "sig": "abc"}, f)

        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

    def test_d02_05_recovered_false_is_unknown(self):
        """D02-05: recovered=False は正常録音とみなさず UNKNOWN と判定されること"""
        uid = "d0205uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "env": "TEST", "unique_id": uid, "start_time": "2026-11-03T10:00:00", "key_id": self.key_id_hex, "sig": "abc", "recovered": False}, f)

        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

    def test_d02_06_recovered_string_is_unknown(self):
        """D02-06: recovered が文字列 "True" 等の真偽値以外は UNKNOWN と判定されること"""
        uid = "d0206uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "env": "TEST", "unique_id": uid, "start_time": "2026-11-03T10:00:00", "key_id": self.key_id_hex, "sig": "abc", "recovered": "True"}, f)

        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
        self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

    def test_d02_07_io_or_permission_error_is_unknown(self):
        """D02-07: 読み込み権限エラーや I/O エラー時はフェイルセーフで UNKNOWN となること"""
        uid = "d0207uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write('{"recovered": true}')

        with patch("builtins.open", side_effect=PermissionError("Permission denied")):
            st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
            self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)
            self.assertTrue(self.app.is_crash_recovered_file(wav_path, key_info=self.key_info))

    def test_d02_08_mismatched_uid_env_or_hmac_is_unknown(self):
        """D02-08: UID不一致・環境不一致・HMAC不一致は UNKNOWN と判定されること"""
        uid = "d0208uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")

        # 1. UID 不一致
        meta_path = self._create_recovered_meta(wav_path, uid="mismatched_uid", env_str="TEST")
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)

        # 2. 環境不一致 (.meta が PRODUCTION なのに WAV/ファイル名が TEST)
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="PRODUCTION")
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)

        # 3. HMAC 署名不一致
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="TEST")
        with open(meta_path, "r", encoding="utf-8") as f:
            d = json.load(f)
        d["sig"] = "0000000000000000000000000000000000000000000000000000000000000000"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        st = self.app.get_recording_lifecycle_status(wav_path, key_info=self.key_info)
        self.assertEqual(st, self.app.RecordingLifecycleStatus.UNKNOWN)

    def test_d02_09_unknown_shows_confirmation_modal(self):
        """D02-09: UNKNOWN 音声の送信時に「録音状態の確認」モーダルが表示されること"""
        uid = "d0209uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("corrupt_meta")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            title_arg = mock_ask.call_args[1].get("title", mock_ask.call_args[0][0] if mock_ask.call_args[0] else "")
            self.assertEqual(title_arg, "録音状態の確認")
            self.assertIn("録音が正常に完了したことを確認できない音声", mock_ask.call_args[1].get("message", ""))
            mock_start_tx.assert_called_once()

    def test_d02_10_unknown_cancel_aborts_send_and_preserves_files(self):
        """D02-10: UNKNOWN 音声でキャンセルすると送信されず、WAVと.metaが保持されること"""
        uid = "d0210uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("corrupt_meta")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            mock_start_tx.assert_not_called()
            self.assertFalse(self.app.is_sending)
            self.assertTrue(os.path.exists(wav_path))
            self.assertTrue(os.path.exists(meta_path))
            self.assertIn("録音状態確認のキャンセル", self.app.status_label.cget("text"))

    def test_d02_11_unknown_agree_proceeds_to_provenance_validation(self):
        """D02-11: UNKNOWN 音声で送信同意した場合、既存の出自・真正性検証が引き続き実行されること"""
        uid = "d0211uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("corrupt_meta")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)

    def test_d02_12_provenance_unaffected_by_meta_corruption(self):
        """D02-12: MESAチャンクが有効な場合、.meta の破損だけを理由に出自検証結果が変化しないこと"""
        uid = "d0212uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = os.path.splitext(wav_path)[0] + ".meta"
        with open(meta_path, "w", encoding="utf-8") as f:
            f.write("corrupted_garbage_content")

        from audio_provenance_validator import AudioProvenanceValidator
        val = AudioProvenanceValidator(active_key=self.key_hex, active_key_id=self.key_id_hex)
        with open(wav_path, "rb") as rf:
            raw_bytes = rf.read()
        prov_status, prov_details = val.validate_in_memory(raw_bytes, filename=os.path.basename(wav_path))
        self.assertEqual(prov_status.value, "VERIFIED_TEST")

    def test_d02_13_tampered_wav_blocked_despite_modal_agree(self):
        """D02-13: TAMPERED 音声は確認モーダルで「送信を続行」を選択しても送信拒否されること"""
        uid = "d0213uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", env_str="TEST")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="TEST")

        # WAV 内の PCM データを意図的に改変（TAMPERED状態にする）
        with open(wav_path, "r+b") as wf:
            wf.seek(44)
            wf.write(b"\xff\xff\xff\xff")

        with open(wav_path, "rb") as rf:
            raw_bytes = rf.read()
        prov_status, _ = self.app.validator.validate_in_memory(raw_bytes, filename=os.path.basename(wav_path))
        self.assertEqual(prov_status.value, "TAMPERED")

        # 送信実行時、TAMPERED により ctk_messagebox.show_error が呼ばれて送信スレッドは開始されない
        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True), \
             patch("ctk_messagebox.show_error") as mock_err, \
             patch("threading.Thread") as mock_thread:
            self.app._on_send_selected(send_mode="normal")
            mock_err.assert_called_once()
            self.assertIn("送信不可 (音声破損または改ざん検知)", mock_err.call_args[0][0])
            mock_thread.assert_not_called()

    def test_d02_14_normal_recording_does_not_show_recovery_modal(self):
        """D02-14: 通常録音の送信時には確認モーダルが表示されず直接送信されること"""
        wav_path = self._create_normal_wav("20261103_100000-20261103_100005_TEST_d0214.wav")
        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no") as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_not_called()
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)


    def test_d02_15_recovered_prod_in_prod_allowed_with_consent(self):
        """D02-15: RECOVERED_PROD は本番環境 (PRODUCTION) で同意モーダルに合意すると送信可能"""
        self.app.current_env = "PRODUCTION"
        uid = "d0215uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_PROD_{uid}.wav")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="PRODUCTION")

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertTrue(self.app.listbox.get(0).startswith("[復旧][本番]"))

        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            self.assertIn("復旧音声の送信確認", mock_ask.call_args[1].get("title", ""))
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)

    def test_d02_16_recovered_prod_in_prod_abort_when_cancelled(self):
        """D02-16: RECOVERED_PROD の送信確認モーダルでキャンセルした場合、送信は中止されファイルは保持される"""
        self.app.current_env = "PRODUCTION"
        uid = "d0216uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_PROD_{uid}.wav")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="PRODUCTION")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            mock_start_tx.assert_not_called()
            self.assertTrue(os.path.exists(wav_path))
            self.assertTrue(os.path.exists(meta_path))

    def test_d02_17_recovered_prod_in_test_strictly_blocked(self):
        """D02-17: RECOVERED_PROD をTEST環境で送信しようとした場合、即座にエラーで遮断される（環境不一致）"""
        self.app.current_env = "TEST"
        uid = "d0217uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_PROD_{uid}.wav")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="PRODUCTION")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.show_error") as mock_err, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_err.assert_called_once()
            mock_start_tx.assert_not_called()
            self.assertIn("環境不一致", mock_err.call_args[0][0])

    def test_d02_18_recovered_test_in_test_allowed_with_consent(self):
        """D02-18: RECOVERED_TEST はTEST環境で同意モーダルに合意すると送信可能"""
        self.app.current_env = "TEST"
        uid = "d0218uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_TEST_{uid}.wav")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="TEST")

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertTrue(self.app.listbox.get(0).startswith("[復旧][テスト]"))

        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)

    def test_d02_19_recovered_test_in_prod_strictly_blocked(self):
        """D02-19: RECOVERED_TEST をPROD環境で送信しようとした場合、即座にエラーで遮断される（環境不一致）"""
        self.app.current_env = "PRODUCTION"
        uid = "d0219uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_TEST_{uid}.wav")
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="TEST")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.show_error") as mock_err, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_err.assert_called_once()
            mock_start_tx.assert_not_called()
            self.assertIn("環境不一致", mock_err.call_args[0][0])

    def test_d02_20_recovered_unknown_in_prod_and_test_blocked(self):
        """D02-20: RECOVERED_UNKNOWN（環境不明）はPROD/TESTいずれの環境でも送信拒絶される"""
        self.app.current_env = "TEST"
        uid = "d0220uid"
        wav_path = self._create_repaired_wav_without_mesa(f"20261103_100000-20261103_100005_TEST_{uid}.wav")
        # .meta に環境不明 (INVALID_ENV) を設定
        meta_path = self._create_recovered_meta(wav_path, uid=uid, env_str="INVALID_ENV")

        self.app.refresh_records_list()
        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.show_error") as mock_err, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_err.assert_called_once()
            mock_start_tx.assert_not_called()
            self.assertIn("環境不明", mock_err.call_args[0][0])

    def test_d02_21_interrupted_recording_requires_confirmation_modal(self):
        """D02-21: INTERRUPTED 録音は送信前に確認モーダルが表示され、同意時のみ送信される"""
        from safe_wave_writer import RecordingStatus
        self.app.current_env = "TEST"
        uid = "d0221uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", rec_status=RecordingStatus.INTERRUPTED)

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertTrue(self.app.listbox.get(0).startswith("[要確認][テスト]"))

        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        # 1. キャンセル時
        with patch("ctk_messagebox.ask_yes_no", return_value=False) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            self.assertIn("録音状態の確認", mock_ask.call_args[1].get("title", ""))
            mock_start_tx.assert_not_called()

        # 2. 同意時
        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)

    def test_d02_22_unknown_status_recording_requires_confirmation_modal(self):
        """D02-22: UNKNOWN 録音は送信前に確認モーダルが表示され、同意時のみ送信される"""
        from safe_wave_writer import RecordingStatus
        self.app.current_env = "TEST"
        uid = "d0222uid"
        wav_path = self._create_mesa_wav(f"20261103_100000-20261103_100005_TEST_{uid}.wav", rec_status=RecordingStatus.UNKNOWN)

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        self.assertTrue(self.app.listbox.get(0).startswith("[要確認][テスト]"))

        self.app.listbox.selection_set(0)
        self.app._on_listbox_select()

        with patch("ctk_messagebox.ask_yes_no", return_value=True) as mock_ask, \
             patch.object(self.app, "_start_transmission_thread") as mock_start_tx:
            self.app._on_send_selected(send_mode="normal")
            mock_ask.assert_called_once()
            self.assertIn("録音状態の確認", mock_ask.call_args[1].get("title", ""))
            mock_start_tx.assert_called_once_with(target_path=wav_path, send_mode="normal", is_external=False)

    def test_d02_23_gui_formatting_for_various_statuses(self):
        """D02-23: 各種録音状態に応じた一覧表示プレフィックスの完全性検証"""
        from safe_wave_writer import RecordingStatus
        # 1. COMPLETED PROD
        p1 = self._create_mesa_wav("20261103_100000-20261103_100005_PROD_fmt001.wav", env_str="PRODUCTION", rec_status=RecordingStatus.COMPLETED)
        # 2. COMPLETED TEST
        p2 = self._create_mesa_wav("20261103_100010-20261103_100015_TEST_fmt002.wav", env_str="TEST", rec_status=RecordingStatus.COMPLETED)
        # 3. INTERRUPTED PROD
        p3 = self._create_mesa_wav("20261103_100020-20261103_100025_PROD_fmt003.wav", env_str="PRODUCTION", rec_status=RecordingStatus.INTERRUPTED)
        # 4. INTERRUPTED TEST
        p4 = self._create_mesa_wav("20261103_100030-20261103_100035_TEST_fmt004.wav", env_str="TEST", rec_status=RecordingStatus.INTERRUPTED)
        # 5. RECOVERED PROD
        p5 = self._create_repaired_wav_without_mesa("20261103_100040-20261103_100045_PROD_fmt005.wav")
        self._create_recovered_meta(p5, uid="fmt005", env_str="PRODUCTION")
        # 6. RECOVERED TEST
        p6 = self._create_repaired_wav_without_mesa("20261103_100050-20261103_100055_TEST_fmt006.wav")
        self._create_recovered_meta(p6, uid="fmt006", env_str="TEST")

        self.app.refresh_records_list()
        items = [self.app.listbox.get(j) for j in range(self.app.listbox.size())]

        def find_item(uid):
            for it in items:
                if uid in it:
                    return it
            return None

        self.assertTrue(find_item("fmt001").startswith("[本番]"), f"COMPLETED PROD: {find_item('fmt001')}")
        self.assertTrue(find_item("fmt002").startswith("[テスト]"), f"COMPLETED TEST: {find_item('fmt002')}")
        self.assertTrue(find_item("fmt003").startswith("[要確認][本番]"), f"INTERRUPTED PROD: {find_item('fmt003')}")
        self.assertTrue(find_item("fmt004").startswith("[要確認][テスト]"), f"INTERRUPTED TEST: {find_item('fmt004')}")
        self.assertTrue(find_item("fmt005").startswith("[復旧][本番]"), f"RECOVERED PROD: {find_item('fmt005')}")
        self.assertTrue(find_item("fmt006").startswith("[復旧][テスト]"), f"RECOVERED TEST: {find_item('fmt006')}")

    def test_d02_24_unsigned_recording_displays_unsigned_tag(self):
        """D02-24: MESAチャンクが存在しない未署名録音はファイル名に関わらず [未署名] (#546e7a) と表示されること"""
        self._create_repaired_wav_without_mesa("20261103_110000-20261103_110005_TEST_unsigned01.wav")
        self.app.refresh_records_list()

        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[未署名]"), f"未署名音声は [未署名] と表示されること: {item_text}")
        self.assertNotIn("[テスト]", item_text)
        color = self.app.listbox.itemcget(0, "fg")
        self.assertEqual(color, "#546e7a")

    def test_d02_25_unverifiable_key_id_displays_unverifiable_tag(self):
        """D02-25: 異なるKeyIDで署名された録音は [署名検証不可] (#c62828) と表示されること"""
        from safe_wave_writer import SafeWaveWriter, RecordingStatus
        wav_path = os.path.join(self.records_dir, "20261103_110010-20261103_110015_TEST_diffkey01.wav")
        writer = SafeWaveWriter(wav_path)
        writer.write_frames(b"\x00\x00" * 8000)
        diff_key_info = {"hmac_key": b"\x99" * 32, "key_id": b"\x88" * 8}
        writer.close(env="TEST", key_info=diff_key_info, rec_status=RecordingStatus.COMPLETED)

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[署名検証不可]"), f"鍵ID不一致音声は [署名検証不可] と表示されること: {item_text}")
        color = self.app.listbox.itemcget(0, "fg")
        self.assertEqual(color, "#c62828")

    def test_d02_26_tampered_audio_displays_tampered_tag(self):
        """D02-26: PCM改ざん音声は [検証不一致] (#d32f2f) と表示されること"""
        wav_path = self._create_mesa_wav("20261103_110020-20261103_110025_TEST_tampered01.wav")
        with open(wav_path, "r+b") as f:
            f.seek(60)
            orig_b = f.read(1)
            f.seek(60)
            f.write(bytes([orig_b[0] ^ 0xFF]))

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[検証不一致]"), f"改ざん音声は [検証不一致] と表示されること: {item_text}")
        color = self.app.listbox.itemcget(0, "fg")
        self.assertEqual(color, "#d32f2f")

    def test_d02_27_invalid_wav_displays_invalid_format_tag(self):
        """D02-27: 破損したWAVファイルは [音声形式異常] (#d32f2f) と表示されること"""
        wav_path = os.path.join(self.records_dir, "20261103_110030-20261103_110035_TEST_invalid01.wav")
        with open(wav_path, "wb") as f:
            f.write(b"RIFF\x10\x00\x00\x00NOTWAVE_CORRUPTED_HEADER")

        self.app.refresh_records_list()
        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[音声形式異常]"), f"破損WAVは [音声形式異常] と表示されること: {item_text}")
        color = self.app.listbox.itemcget(0, "fg")
        self.assertEqual(color, "#d32f2f")

    def test_d02_28_unsigned_fault_recording_displays_fault_tag(self):
        """D02-28: 録音時署名失敗 (_unsigned_) は [未署名・録音時エラー] (#c62828) と表示されること"""
        self._create_repaired_wav_without_mesa("20261103_110040-20261103_110045_TEST_unsigned_fault01.wav")
        self.app.refresh_records_list()

        self.assertEqual(self.app.listbox.size(), 1)
        item_text = self.app.listbox.get(0)
        self.assertTrue(item_text.startswith("[未署名・録音時エラー]"), f"録音時署名失敗は [未署名・録音時エラー] と表示されること: {item_text}")
        color = self.app.listbox.itemcget(0, "fg")
        self.assertEqual(color, "#c62828")

if __name__ == "__main__":
    unittest.main()
