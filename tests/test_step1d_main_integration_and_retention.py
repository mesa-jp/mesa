"""Step 1D: audio_retention_policy.py & main.py 統合テスト。

検証対象:
1. 保持ポリシー判定（DELETE_ON_SOAP_RECEIPT / KEEP_UNTIL_CONFIRM_OR_EXIT）および一体削除 (delete_recording_with_dek)
2. main.py の全削除経路（手動削除・SOAP受領後自動削除・終了時PRODパージ・キャンセル・起動時空クラッシュ清掃）での
   `.mesaenc` ＋ DEK 同時破棄と、ファイルロック時の DEK 保全
3. `[録音中断]`（VALID_INTERRUPTED）と `[復旧]`（INCOMPLETE_CRASH）と `[旧形式・未暗号化]`（旧 .wav）の厳密な出し分け
4. 起動時 `.mesaenc` クラッシュ復旧（末尾半端バイト切り詰め）＆ 孤児 DEK 清掃（旧 .wav 環境での安全動作含む）
5. `play_from_seconds()` オンメモリ復号再生と、`sd.stop()` -> `secure_zero_bytearray()` の厳密な順序保証
6. main.py 録音経路の暗号化必須ガード（未暗号化 .wav へのフォールバック遮断）
"""

from __future__ import annotations

import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

import app_paths
from audio_provenance_validator import RecordingStatus
from audio_retention_policy import (
    AudioRetentionMode,
    AudioRetentionPolicy,
    delete_recording_with_dek,
)
from encrypted_audio_container import (
    ContainerStatus,
    EncryptedAudioWriter,
    inspect_mesaenc_file,
    secure_zero_bytearray,
)
import main
from main import MeSAPrototypeApp
from recording_key_store import ENV_PROD, ENV_TEST, InMemoryDekStore, generate_rec_id_hex


def _make_pcm(seconds: float, sample_rate: int = 16000) -> bytes:
    n = int(round(seconds * sample_rate))
    buf = bytearray(n * 2)
    for i in range(n):
        struct.pack_into("<h", buf, i * 2, ((i * 97) % 30000) - 15000)
    return bytes(buf)


def _create_mesaenc(
    filepath: str,
    env: str,
    dek_store: InMemoryDekStore,
    *,
    seconds: float = 2.0,
    rec_status: RecordingStatus = RecordingStatus.COMPLETED,
    chunk_seconds: float = 0.5,
    simulate_crash_tail_bytes: int = 0,
    simulate_empty_crash: bool = False,
) -> str:
    writer = EncryptedAudioWriter(
        filepath,
        env=env,
        key_store=dek_store,
        sample_rate=16000,
        channels=1,
        chunk_seconds=chunk_seconds,
    )
    rec_id = writer.rec_id
    if simulate_empty_crash:
        # 1 フレームもフラッシュせずにクラッシュした状態を模擬
        writer.write_pcm(_make_pcm(0.1))
        assert writer._fh is not None
        writer._fh.close()
        writer._fh = None
        return rec_id

    writer.write_pcm(_make_pcm(seconds))
    writer.close(rec_status=rec_status)

    if simulate_crash_tail_bytes > 0:
        with open(filepath, "rb") as fh:
            full = fh.read()
        # 最終フレームの途中（末尾から simulate_crash_tail_bytes だけ手前）で切断
        with open(filepath, "wb") as fh:
            fh.write(full[:-simulate_crash_tail_bytes])

    return rec_id


class TestAudioRetentionPolicyUnit(unittest.TestCase):
    def test_policy_modes_and_whitelist(self) -> None:
        p_now = AudioRetentionPolicy(AudioRetentionMode.DELETE_ON_SOAP_RECEIPT)
        self.assertTrue(p_now.should_delete_after_soap(env="PRODUCTION", send_mode="normal", is_external=False).should_delete)
        self.assertTrue(p_now.should_delete_after_soap(env="TEST", send_mode="normal", is_external=False).should_delete)
        self.assertFalse(p_now.should_delete_after_soap(env="TEST", send_mode="keep_audio", is_external=False).should_delete)
        self.assertFalse(p_now.should_delete_after_soap(env="TEST", send_mode="normal", is_external=True).should_delete)
        self.assertTrue(p_now.should_purge_on_exit(is_prod_recording=True))
        self.assertFalse(p_now.should_purge_on_exit(is_prod_recording=False))

        p_defer = AudioRetentionPolicy(AudioRetentionMode.KEEP_UNTIL_CONFIRM_OR_EXIT)
        dec = p_defer.should_delete_after_soap(env="PRODUCTION", send_mode="normal", is_external=False)
        self.assertFalse(dec.should_delete)
        self.assertEqual(dec.reason, "deferred_until_confirm_or_exit")
        self.assertTrue(p_defer.should_purge_on_exit(is_prod_recording=True))

    def test_delete_recording_with_dek_consistency(self) -> None:
        store = InMemoryDekStore()
        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. 正常削除 -> .mesaenc と DEK が両方消える
            p_ok = os.path.join(tmpdir, "20261229_100000-20261229_100002_PROD_11111111.mesaenc")
            rid_ok = _create_mesaenc(p_ok, ENV_PROD, store)
            out_ok = delete_recording_with_dek(p_ok, store)
            self.assertTrue(out_ok.file_deleted)
            self.assertTrue(out_ok.dek_deleted)
            self.assertEqual(out_ok.rec_id, rid_ok)
            self.assertFalse(os.path.exists(p_ok))
            self.assertIsNone(store.get_key(rid_ok))

            # 2. ファイルロックで削除失敗 -> DEK を先に消さず保全する
            p_locked = os.path.join(tmpdir, "20261229_100100-20261229_100102_PROD_22222222.mesaenc")
            rid_locked = _create_mesaenc(p_locked, ENV_PROD, store)
            out_locked = delete_recording_with_dek(p_locked, store, remove_file_fn=lambda _p: False)
            self.assertFalse(out_locked.file_deleted)
            self.assertFalse(out_locked.dek_deleted)
            self.assertTrue(os.path.exists(p_locked))
            self.assertIsNotNone(store.get_key(rid_locked))

            # 3. ヘッダ破損 / 0バイトの壊れた .mesaenc でも削除がブロックされず消去できること
            p_corrupt = os.path.join(tmpdir, "20261229_100150-20261229_100152_PROD_deadbeef.mesaenc")
            Path(p_corrupt).write_bytes(b"BROKEN_NOT_MSEN")
            out_corrupt = delete_recording_with_dek(p_corrupt, store)
            self.assertTrue(out_corrupt.file_deleted)
            self.assertTrue(out_corrupt.dek_deleted)
            self.assertIsNone(out_corrupt.rec_id)
            self.assertFalse(os.path.exists(p_corrupt))

            p_zero = os.path.join(tmpdir, "20261229_100155-20261229_100156_PROD_00000000.mesaenc")
            Path(p_zero).write_bytes(b"")
            out_zero = delete_recording_with_dek(p_zero, store)
            self.assertTrue(out_zero.file_deleted)
            self.assertFalse(os.path.exists(p_zero))

            # 4. 旧 .wav + .meta -> 両方削除、DEK ストアには一切触れない
            wav_p = os.path.join(tmpdir, "20261229_100200-20261229_100202_TEST_33333333.wav")
            meta_p = os.path.splitext(wav_p)[0] + ".meta"
            Path(wav_p).write_bytes(b"RIFFdummy")
            Path(meta_p).write_text("{}", encoding="utf-8")
            out_wav = delete_recording_with_dek(wav_p, store)
            self.assertTrue(out_wav.file_deleted)
            self.assertTrue(out_wav.meta_deleted)
            self.assertFalse(os.path.exists(wav_p))
            self.assertFalse(os.path.exists(meta_p))
            # 先ほど残した rid_locked が無傷であること
            self.assertIsNotNone(store.get_key(rid_locked))


class TestMainEncryptedIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root_path = Path(self.tmp_root.name)
        self.records_dir = self.root_path / "records"
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self._orig_override = app_paths._OVERRIDE_APP_DATA_ROOT
        app_paths._OVERRIDE_APP_DATA_ROOT = self.root_path
        self._p_ctk = patch("customtkinter.windows.ctk_tk.CTk._windows_set_titlebar_color")
        self._p_top = patch("customtkinter.windows.ctk_toplevel.CTkToplevel._windows_set_titlebar_color")
        self._p_ctk.start()
        self._p_top.start()

        self.dek_store = InMemoryDekStore()
        self.app: MeSAPrototypeApp | None = None

    def tearDown(self) -> None:
        if self.app is not None:
            try:
                self.app._clear_playback_buffer()
                self.app.destroy()
            except Exception:
                pass
            self.app = None
        self._p_top.stop()
        self._p_ctk.stop()
        app_paths._OVERRIDE_APP_DATA_ROOT = self._orig_override
        try:
            self.tmp_root.cleanup()
        except Exception:
            pass

    def _start_app(self) -> MeSAPrototypeApp:
        app = MeSAPrototypeApp(
            records_dir=str(self.records_dir),
            require_terms_consent=False,
            dek_store=self.dek_store,
        )
        app.withdraw()
        self.app = app
        return app

    def test_startup_recovery_orphan_cleanup_and_strict_ui_badges(self) -> None:
        """起動時の .mesaenc クラッシュ復旧・0フレーム清掃・孤児DEK清掃・3種バッジ出し分けを検証。"""
        # 1. 正常完了 .mesaenc (PROD)
        p_ok = str(self.records_dir / "20261229_100000-20261229_100002_PROD_aaaaaaaa.mesaenc")
        rid_ok = _create_mesaenc(p_ok, ENV_PROD, self.dek_store, rec_status=RecordingStatus.COMPLETED)

        # 2. 生存中異常停止 .mesaenc (PROD, VALID_INTERRUPTED) -> [録音中断][本番]
        p_int = str(self.records_dir / "20261229_100500-20261229_100502_PROD_bbbbbbbb.mesaenc")
        rid_int = _create_mesaenc(p_int, ENV_PROD, self.dek_store, rec_status=RecordingStatus.INTERRUPTED)

        # 3. クラッシュ中断一時 .mesaenc (PROD, 末尾半端バイト 12B あり) -> 起動時復旧で [復旧][本番]
        p_crash = str(self.records_dir / "temp_recording_PROD_cccccccc.mesaenc")
        rid_crash = _create_mesaenc(
            p_crash, ENV_PROD, self.dek_store, seconds=2.0, chunk_seconds=0.5, simulate_crash_tail_bytes=12
        )

        # 4. 0 フレーム空クラッシュ一時 .mesaenc -> 起動時にファイル＋DEKごと破棄
        p_empty = str(self.records_dir / "temp_recording_PROD_dddddddd.mesaenc")
        rid_empty = _create_mesaenc(p_empty, ENV_PROD, self.dek_store, simulate_empty_crash=True)

        # 5. 実体ファイルが存在しない孤児 DEK -> 起動時孤児清掃で破棄
        rid_orphan = generate_rec_id_hex()
        self.dek_store.create_key(rid_orphan, ENV_PROD)

        # 6. 旧バージョン未暗号化 .wav -> 一覧に [旧形式・未暗号化] が付く
        p_legacy = str(self.records_dir / "20261229_090000-20261229_090001_TEST_eeeeeeee.wav")
        with wave.open(p_legacy, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 16000)

        app = self._start_app()

        # 0 フレーム空クラッシュと孤児 DEK は破棄され、有効な 3 件の DEK はすべて保護されていること
        self.assertFalse(os.path.exists(p_empty))
        self.assertIsNone(self.dek_store.get_key(rid_empty))
        self.assertIsNone(self.dek_store.get_key(rid_orphan))
        for kept_rid in (rid_ok, rid_int, rid_crash):
            self.assertIsNotNone(self.dek_store.get_key(kept_rid))

        # クラッシュ一時ファイルは正規名へリネームされ、末尾半端バイトが切り詰められていること
        self.assertFalse(os.path.exists(p_crash))
        recovered_candidates = [
            f for f in os.listdir(self.records_dir)
            if f.endswith(".mesaenc") and rid_crash[:8] in f
        ]
        self.assertEqual(len(recovered_candidates), 1)
        rec_path = os.path.join(self.records_dir, recovered_candidates[0])
        rec_info = inspect_mesaenc_file(rec_path, self.dek_store)
        self.assertEqual(rec_info.status, ContainerStatus.INCOMPLETE_CRASH)
        self.assertEqual(rec_info.truncated_tail_bytes, 0)

        # UI 一覧のバッジ厳密検証
        items = [app.listbox.get(i) for i in range(app.listbox.size())]
        item_ok = next(it for it in items if "aaaaaaaa" in it)
        item_int = next(it for it in items if "bbbbbbbb" in it)
        item_rec = next(it for it in items if rid_crash[:8] in it)
        item_leg = next(it for it in items if "eeeeeeee" in it)

        self.assertTrue(item_ok.startswith("[本番] "), f"Normal: {item_ok}")
        self.assertNotIn("[旧形式・未暗号化]", item_ok)

        self.assertTrue(item_int.startswith("[録音中断][本番]"), f"Live interrupted: {item_int}")
        self.assertNotIn("[復旧]", item_int)

        self.assertTrue(item_rec.startswith("[復旧][本番]"), f"Crash recovered: {item_rec}")
        self.assertNotIn("[録音中断]", item_rec)

        self.assertIn("[旧形式・未暗号化]", item_leg)

        # PROD 残存件数に 3 件の .mesaenc が正しく含まれていること
        prod_rem = app.get_remaining_prod_recordings()
        self.assertEqual(len(prod_rem), 3)

    def test_orphan_cleanup_is_safe_on_legacy_wav_only_environment(self) -> None:
        """旧 .wav しか存在しない環境でも起動時孤児 DEK 清掃が誤動作しないこと。"""
        p_legacy = str(self.records_dir / "20261229_090000-20261229_090001_TEST_12345678.wav")
        with wave.open(p_legacy, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 8000)

        app = self._start_app()
        res = app.cleanup_orphan_deks_on_startup()
        self.assertIsNotNone(res)
        assert res is not None
        self.assertFalse(res.aborted)
        self.assertEqual(res.deleted_rec_ids, ())
        self.assertTrue(os.path.exists(p_legacy))

    def test_play_from_seconds_and_sd_stop_before_zero_fill_order(self) -> None:
        """play_from_seconds() オンメモリ再生および sd.stop() -> ゼロ埋めの厳密順序を検証。"""
        p_enc = str(self.records_dir / "20261229_110000-20261229_110003_TEST_99999999.mesaenc")
        _create_mesaenc(p_enc, ENV_TEST, self.dek_store, seconds=3.0, chunk_seconds=1.0)
        app = self._start_app()

        call_order: list[str] = []
        orig_clear = app._clear_playback_buffer

        def tracked_stop():
            call_order.append("sd.stop")

        def tracked_clear():
            arr = app.playback_audio_data
            if arr is not None:
                call_order.append("clear_buffer")
            return orig_clear()

        with patch("main.sd.play") as mock_play, \
             patch("main.sd.stop", side_effect=tracked_stop):
            ok = app.play_from_seconds(1.5, filepath=p_enc)
            self.assertTrue(ok)
            self.assertTrue(app.is_playing)
            mock_play.assert_called_once()
            played_samples = mock_play.call_args[0][0]
            # 3.0s のうち 1.5s 地点から再生 -> 約 1.5s = 24,000 サンプル
            self.assertAlmostEqual(len(played_samples), 24000, delta=64)
            # 停止前は非ゼロ音声サンプルが含まれていること
            self.assertGreater(int(abs(played_samples).max()), 0)
            arr_ref = app.playback_audio_data
            self.assertIsNotNone(arr_ref)

            with patch.object(app, "_clear_playback_buffer", side_effect=tracked_clear):
                app._on_stop_playback()

        # 必ず sd.stop が clear_buffer (ゼロ埋め) より先に呼ばれていること
        self.assertEqual(call_order, ["sd.stop", "clear_buffer"])
        self.assertFalse(app.is_playing)
        self.assertIsNone(app.playback_audio_data)
        self.assertIsNone(app._playback_pcm_buffer)
        # 再生配列の中身がすべて 0 埋めされていること
        assert arr_ref is not None
        self.assertEqual(int(abs(arr_ref).max()), 0)

    def test_all_deletion_paths_remove_both_mesaenc_and_dek(self) -> None:
        """手動削除・SOAP受領後自動削除・終了時パージのいずれでも .mesaenc と DEK の両方が消えること。"""
        p_manual = str(self.records_dir / "20261229_120000-20261229_120002_TEST_aaaa1111.mesaenc")
        p_auto = str(self.records_dir / "20261229_120100-20261229_120102_PROD_bbbb2222.mesaenc")
        p_keep = str(self.records_dir / "20261229_120200-20261229_120202_TEST_cccc3333.mesaenc")
        p_exit = str(self.records_dir / "20261229_120300-20261229_120302_PROD_dddd4444.mesaenc")

        rid_manual = _create_mesaenc(p_manual, ENV_TEST, self.dek_store)
        rid_auto = _create_mesaenc(p_auto, ENV_PROD, self.dek_store)
        rid_keep = _create_mesaenc(p_keep, ENV_TEST, self.dek_store)
        rid_exit = _create_mesaenc(p_exit, ENV_PROD, self.dek_store)

        app = self._start_app()

        # 1. 手動削除
        idx_manual = next(i for i in range(app.listbox.size()) if "aaaa1111" in app.listbox.get(i))
        app.listbox.selection_clear(0, "end")
        app.listbox.selection_set(idx_manual)
        app._on_listbox_select()
        with patch("main.ctk_messagebox.ask_yes_no", return_value=True):
            app._on_delete_selected()
        self.assertFalse(os.path.exists(p_manual))
        self.assertIsNone(self.dek_store.get_key(rid_manual))

        # 2. SOAP 受領後の自動削除 (normal)
        ok_res = {"success": True, "text": "S) OK\nO) OK", "finish_reason": "STOP", "is_mock": True}
        app._on_transmission_finished(
            result=ok_res,
            snapshot_target_path=p_auto,
            snapshot_send_mode="normal",
            snapshot_is_external=False,
            snapshot_env="PRODUCTION",
        )
        self.assertFalse(os.path.exists(p_auto))
        self.assertIsNone(self.dek_store.get_key(rid_auto))

        # 3. SOAP 受領後の keep_audio（保持モード）-> ファイルも DEK も残る
        app._on_transmission_finished(
            result=ok_res,
            snapshot_target_path=p_keep,
            snapshot_send_mode="keep_audio",
            snapshot_is_external=False,
            snapshot_env="TEST",
        )
        self.assertTrue(os.path.exists(p_keep))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))

        # 4. 終了時パージ経路 (_delete_recording_file) -> PROD のファイル＋DEK 破棄
        prod_rem = app.get_remaining_prod_recordings()
        self.assertEqual(prod_rem, [p_exit])
        for p in prod_rem:
            out = app._delete_recording_file(p)
            self.assertTrue(out.file_deleted)
            self.assertTrue(out.dek_deleted)
        self.assertFalse(os.path.exists(p_exit))
        self.assertIsNone(self.dek_store.get_key(rid_exit))

        # 保持対象の TEST 音声＋DEK は無傷
        self.assertTrue(os.path.exists(p_keep))
        self.assertIsNotNone(self.dek_store.get_key(rid_keep))

    def test_main_recorder_enforces_encryption_and_refuses_plaintext_fallback(self) -> None:
        """main.py の録音経路は必ず暗号化モードとなり、key_store 欠落時は未暗号化 .wav へフォールバックしない。"""
        app = self._start_app()
        self.assertTrue(app.recorder.uses_encrypted_container)

        # 万一 key_store が外れた場合は録音開始を Fail-Closed で拒否
        app.recorder.key_store = None
        with patch.object(app, "_show_error_dialog") as mock_err:
            app._proceed_with_recording_start()
        mock_err.assert_called_once()
        self.assertFalse(app.is_recording)


if __name__ == "__main__":
    unittest.main()
