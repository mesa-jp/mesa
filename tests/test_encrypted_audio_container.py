"""encrypted_audio_container.py (`.mesaenc` Format v1) の包括的単体テスト。"""

from __future__ import annotations

import os
import struct
import tempfile
import unittest

from audio_provenance_validator import RecordingStatus
from encrypted_audio_container import (
    ContainerStatus,
    EncryptedAudioWriter,
    FRAME_FLAG_IS_FINAL,
    FRAME_FLAG_IS_INTERRUPTED,
    MESAENC_FRAME_HEADER_FORMAT,
    MESAENC_FRAME_HEADER_SIZE,
    MESAENC_HEADER_SIZE,
    MESAENC_TAG_SIZE,
    decrypt_and_verify_mesaenc,
    decrypt_and_verify_mesaenc_file,
    inspect_mesaenc_file,
    parse_mesaenc_header_file,
    recover_crashed_mesaenc_file,
    secure_zero_bytearray,
)
from recording_key_store import (
    ENV_PROD,
    ENV_TEST,
    InMemoryDekStore,
    RecordingKeyStoreError,
    generate_rec_id_hex,
)


def _make_pcm(seconds: float, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """決定的なテスト用 16-bit PCM バイト列を生成する（鋸歯波パターン）。"""
    n_samples = int(round(seconds * sample_rate * channels))
    buf = bytearray(n_samples * 2)
    for i in range(n_samples):
        val = ((i * 137) % 65536) - 32768
        struct.pack_into("<h", buf, i * 2, val)
    return bytes(buf)


def _split_frames(raw: bytes) -> list[tuple[int, int, int, bytes]]:
    """テスト改ざん用: `.mesaenc` の各フレーム `(seq, flags, ct_len, raw_frame_bytes)` を抽出する。"""
    frames = []
    offset = MESAENC_HEADER_SIZE
    while offset < len(raw):
        seq, flags, ct_len = struct.unpack(
            MESAENC_FRAME_HEADER_FORMAT,
            raw[offset:offset + MESAENC_FRAME_HEADER_SIZE],
        )
        end = offset + MESAENC_FRAME_HEADER_SIZE + ct_len + MESAENC_TAG_SIZE
        frames.append((seq, flags, ct_len, raw[offset:end]))
        offset = end
    return frames


class TestEncryptedAudioContainerRoundtrip(unittest.TestCase):
    def test_multi_chunk_completed_roundtrip(self) -> None:
        store = InMemoryDekStore()
        pcm = _make_pcm(7.5)  # 3s + 3s + 1.5s => 3 フレーム

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "rec_prod.mesaenc")
            with EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0) as writer:
                # 小刻みに書き込んで 3 秒チャンクバッファリングを検証
                step = 3200  # 0.1s
                for pos in range(0, len(pcm), step):
                    writer.write_pcm(pcm[pos:pos + step])
                rec_id = writer.rec_id
                writer.close(RecordingStatus.COMPLETED)

            # ファイル上に平文 PCM パターンが露出していないこと
            with open(fpath, "rb") as fh:
                disk_bytes = fh.read()
            self.assertNotIn(pcm[:1024], disk_bytes)

            # ヘッダのみ高速読取（復号なし）
            hdr, err_st, err_msg = parse_mesaenc_header_file(fpath)
            self.assertIsNone(err_st, err_msg)
            assert hdr is not None
            self.assertEqual(hdr.env, ENV_PROD)
            self.assertEqual(hdr.rec_id, rec_id)
            self.assertEqual(hdr.sample_rate, 16000)
            self.assertEqual(hdr.channels, 1)

            # 完全復号・検証
            res = decrypt_and_verify_mesaenc_file(fpath, store)
            self.assertEqual(res.status, ContainerStatus.VALID_COMPLETED)
            self.assertTrue(res.is_valid_complete)
            self.assertEqual(res.recording_status, RecordingStatus.COMPLETED)
            self.assertEqual(res.frame_count, 3)
            self.assertAlmostEqual(res.duration_sec, 7.5, places=3)
            self.assertEqual(bytes(res.pcm_data or b""), pcm)

            # clear_pcm() による 0 埋め解放
            res.clear_pcm()
            self.assertIsNone(res.pcm_data)

            # 平文を保持しない inspect_mesaenc_file
            info = inspect_mesaenc_file(fpath, store)
            self.assertEqual(info.status, ContainerStatus.VALID_COMPLETED)
            self.assertEqual(info.frame_count, 3)
            self.assertEqual(info.total_pcm_bytes, len(pcm))

    def test_exact_chunk_boundary_writes_empty_final_frame(self) -> None:
        store = InMemoryDekStore()
        pcm = _make_pcm(6.0)  # ちょうど 3s x 2 => 残余 0B の終端認証フレーム (seq=2) が付く

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "exact.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_TEST, store, chunk_seconds=3.0)
            flushed = writer.write_pcm(pcm)
            self.assertEqual(flushed, 2)
            writer.close(RecordingStatus.COMPLETED)

            res = decrypt_and_verify_mesaenc_file(fpath, store)
            self.assertEqual(res.status, ContainerStatus.VALID_COMPLETED)
            self.assertEqual(res.frame_count, 3)
            self.assertEqual(bytes(res.pcm_data or b""), pcm)
            self.assertEqual(res.header.env, ENV_TEST)  # type: ignore[union-attr]

    def test_graceful_interrupted_flag_preserved(self) -> None:
        """マイク切断・オーバーフロー等のアプリ生存中異常停止 (RecordingStatus.INTERRUPTED) が保全されること。"""
        store = InMemoryDekStore()
        pcm = _make_pcm(4.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "interrupted.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            writer.write_pcm(pcm)
            writer.close(RecordingStatus.INTERRUPTED)

            res = decrypt_and_verify_mesaenc_file(fpath, store)
            self.assertEqual(res.status, ContainerStatus.VALID_INTERRUPTED)
            self.assertTrue(res.is_valid_complete)
            self.assertEqual(res.recording_status, RecordingStatus.INTERRUPTED)
            self.assertEqual(bytes(res.pcm_data or b""), pcm)

    def test_abort_removes_file_and_dek(self) -> None:
        store = InMemoryDekStore()
        pcm = _make_pcm(4.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "aborted.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            rec_id = writer.rec_id
            writer.write_pcm(pcm)
            self.assertTrue(os.path.exists(fpath))
            self.assertIsNotNone(store.get_key(rec_id))

            writer.abort()
            self.assertFalse(os.path.exists(fpath))
            self.assertIsNone(store.get_key(rec_id))

            # abort 後の再書き込み・close は拒否
            with self.assertRaises(RuntimeError):
                writer.write_pcm(b"\x00\x00")
            with self.assertRaises(RuntimeError):
                writer.close()

    def test_writer_open_failure_rolls_back_dek(self) -> None:
        store = InMemoryDekStore()
        rec_id = generate_rec_id_hex()
        with tempfile.TemporaryDirectory() as tmpdir:
            # ディレクトリ自身をファイルパスとして渡して open() を失敗させる
            with self.assertRaises(OSError):
                EncryptedAudioWriter(tmpdir, ENV_PROD, store, rec_id=rec_id)
            self.assertIsNone(store.get_key(rec_id))

    def test_secure_zero_bytearray(self) -> None:
        buf = bytearray(b"secret-pcm-payload")
        secure_zero_bytearray(buf)
        self.assertEqual(len(buf), 0)


class TestEncryptedAudioTamperDetection(unittest.TestCase):
    def _create_sample_container(self, store: InMemoryDekStore, seconds: float = 7.0) -> tuple[bytes, bytes, str]:
        pcm = _make_pcm(seconds)
        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "sample.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            rec_id = writer.rec_id
            writer.write_pcm(pcm)
            writer.close(RecordingStatus.COMPLETED)
            with open(fpath, "rb") as fh:
                return fh.read(), pcm, rec_id

    def test_header_env_flip_detected_as_tampered(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store)
        mutated = bytearray(raw)
        mutated[6] = 2  # env_tag: PROD(1) -> TEST(2)
        res = decrypt_and_verify_mesaenc(mutated, store)
        self.assertEqual(res.status, ContainerStatus.TAMPERED)
        self.assertIsNone(res.pcm_data)

    def test_header_sample_rate_flip_breaks_aad(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store)
        mutated = bytearray(raw)
        # sample_rate (offset 32..36): 16000 -> 48000 (許可値への書き換えでも header_hash AAD が不一致)
        struct.pack_into("<I", mutated, 32, 48000)
        res = decrypt_and_verify_mesaenc(mutated, store)
        self.assertEqual(res.status, ContainerStatus.TAMPERED)
        self.assertIsNone(res.pcm_data)

    def test_ciphertext_and_tag_bitflip_detected(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store)

        # 暗号文 1 ビット反転
        m_ct = bytearray(raw)
        m_ct[MESAENC_HEADER_SIZE + MESAENC_FRAME_HEADER_SIZE + 10] ^= 0x01
        self.assertEqual(decrypt_and_verify_mesaenc(m_ct, store).status, ContainerStatus.TAMPERED)

        # 認証タグ 1 ビット反転
        m_tag = bytearray(raw)
        m_tag[-1] ^= 0x80
        self.assertEqual(decrypt_and_verify_mesaenc(m_tag, store).status, ContainerStatus.TAMPERED)

    def test_frame_reorder_drop_duplicate_detected(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store, seconds=7.0)  # 3 frames: 0, 1, 2
        hdr = raw[:MESAENC_HEADER_SIZE]
        frames = _split_frames(raw)
        self.assertEqual(len(frames), 3)

        # 順序入替 (1, 0, 2)
        reordered = hdr + frames[1][3] + frames[0][3] + frames[2][3]
        self.assertEqual(decrypt_and_verify_mesaenc(reordered, store).status, ContainerStatus.TAMPERED)

        # 中間フレーム削除 (0, 2)
        dropped = hdr + frames[0][3] + frames[2][3]
        self.assertEqual(decrypt_and_verify_mesaenc(dropped, store).status, ContainerStatus.TAMPERED)

        # フレーム複製 (0, 0, 1, 2)
        duplicated = hdr + frames[0][3] + frames[0][3] + frames[1][3] + frames[2][3]
        self.assertEqual(decrypt_and_verify_mesaenc(duplicated, store).status, ContainerStatus.TAMPERED)

    def test_trailing_bytes_after_final_frame_detected(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store)
        res = decrypt_and_verify_mesaenc(raw + b"\x00", store)
        self.assertEqual(res.status, ContainerStatus.TAMPERED)
        self.assertIsNone(res.pcm_data)

    def test_forged_final_flag_on_truncated_file_detected(self) -> None:
        """途中フレームの frame_flags を is_final=1 に偽装しても AAD 検証で拒否されること。"""
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store, seconds=7.0)
        hdr = raw[:MESAENC_HEADER_SIZE]
        frames = _split_frames(raw)
        f0 = bytearray(frames[0][3])
        f0[4] = FRAME_FLAG_IS_FINAL  # 元は 0x00
        forged = hdr + bytes(f0)
        res = decrypt_and_verify_mesaenc(forged, store, allow_incomplete_crash=True)
        self.assertEqual(res.status, ContainerStatus.TAMPERED)

    def test_interrupted_flag_without_final_flag_detected(self) -> None:
        store = InMemoryDekStore()
        raw, _, _ = self._create_sample_container(store, seconds=4.0)
        mutated = bytearray(raw)
        mutated[MESAENC_HEADER_SIZE + 4] = FRAME_FLAG_IS_INTERRUPTED  # is_final=0, is_interrupted=1
        res = decrypt_and_verify_mesaenc(mutated, store, allow_incomplete_crash=True)
        self.assertEqual(res.status, ContainerStatus.TAMPERED)

    def test_missing_key_and_key_store_error_and_version_and_size_limit(self) -> None:
        store = InMemoryDekStore()
        raw, pcm, rec_id = self._create_sample_container(store, seconds=4.0)

        # メモリ上限ガード超過
        res_limit = decrypt_and_verify_mesaenc(raw, store, max_pcm_bytes=len(pcm) - 10)
        self.assertEqual(res_limit.status, ContainerStatus.SIZE_EXCEEDED)
        self.assertIsNone(res_limit.pcm_data)

        # 未知バージョン (v2)
        m_ver = bytearray(raw)
        struct.pack_into("<H", m_ver, 4, 2)
        self.assertEqual(decrypt_and_verify_mesaenc(m_ver, store).status, ContainerStatus.UNSUPPORTED_VERSION)

        # 未知ヘッダフラグ
        m_hflag = bytearray(raw)
        m_hflag[7] = 0x01
        self.assertEqual(decrypt_and_verify_mesaenc(m_hflag, store).status, ContainerStatus.UNSUPPORTED_VERSION)

        # キーストア障害
        store.fail_on_get = True
        self.assertEqual(decrypt_and_verify_mesaenc(raw, store).status, ContainerStatus.KEY_STORE_ERROR)
        store.fail_on_get = False

        # DEK 破棄後は復号不能 (KEY_MISSING)
        store.delete_key(rec_id)
        self.assertEqual(decrypt_and_verify_mesaenc(raw, store).status, ContainerStatus.KEY_MISSING)


class TestCrashRecoverySemantics(unittest.TestCase):
    def test_crash_without_final_and_partial_tail_recovery(self) -> None:
        """電源断相当（is_final=1 不在＋末尾半端書込み）を安全に復旧できること。"""
        store = InMemoryDekStore()
        pcm = _make_pcm(7.5)  # 3s (frame 0) + 3s (frame 1) + 1.5s (frame 2 final)
        expected_2frames_pcm = pcm[:16000 * 2 * 6]  # 最初の 6 秒分

        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "crashed.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            writer.write_pcm(pcm)
            writer.close(RecordingStatus.COMPLETED)

            with open(fpath, "rb") as fh:
                full_raw = fh.read()
            frames = _split_frames(full_raw)
            valid_end = MESAENC_HEADER_SIZE + len(frames[0][3]) + len(frames[1][3])

            # frame 2 の途中で切れたクラッシュファイルを模擬（ヘッダ+暗号文の途中 120B だけ残存）
            crashed_raw = full_raw[:valid_end + 120]
            with open(fpath, "wb") as fh:
                fh.write(crashed_raw)

            # 通常モード (allow_incomplete_crash=False): 平文は返さず INCOMPLETE_CRASH を通知
            res_strict = decrypt_and_verify_mesaenc_file(fpath, store, allow_incomplete_crash=False)
            self.assertEqual(res_strict.status, ContainerStatus.INCOMPLETE_CRASH)
            self.assertIsNone(res_strict.pcm_data)
            self.assertEqual(res_strict.frame_count, 2)
            self.assertEqual(res_strict.truncated_tail_bytes, 120)

            # 復旧モード (allow_incomplete_crash=True): 正常認証済み 2 フレーム (6 秒分) を復元
            res_rec = decrypt_and_verify_mesaenc_file(fpath, store, allow_incomplete_crash=True)
            self.assertEqual(res_rec.status, ContainerStatus.INCOMPLETE_CRASH)
            self.assertEqual(res_rec.recording_status, RecordingStatus.INTERRUPTED)
            self.assertEqual(res_rec.frame_count, 2)
            self.assertEqual(res_rec.truncated_tail_bytes, 120)
            self.assertEqual(bytes(res_rec.pcm_data or b""), expected_2frames_pcm)

            # recover_crashed_mesaenc_file: 末尾の半端 120B だけを切り詰め、is_final=0 のまま保全
            info = recover_crashed_mesaenc_file(fpath, store)
            self.assertEqual(info.status, ContainerStatus.INCOMPLETE_CRASH)
            self.assertEqual(info.frame_count, 2)
            self.assertEqual(info.truncated_tail_bytes, 0)
            self.assertEqual(os.path.getsize(fpath), valid_end)

    def test_crash_before_first_frame_is_incomplete_empty(self) -> None:
        store = InMemoryDekStore()
        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "header_only.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            # 1 秒だけ書いて close() せずにハンドル強制クローズ（クラッシュ模擬）
            writer.write_pcm(_make_pcm(1.0))
            assert writer._fh is not None
            writer._fh.close()
            writer._fh = None

            res = decrypt_and_verify_mesaenc_file(fpath, store, allow_incomplete_crash=True)
            self.assertEqual(res.status, ContainerStatus.INCOMPLETE_EMPTY)
            self.assertIsNone(res.pcm_data)
            self.assertEqual(res.frame_count, 0)

    def test_tampered_complete_frame_not_downgraded_to_crash(self) -> None:
        """is_final=1 不在であっても、完全長フレームのタグが破損していれば必ず TAMPERED（クラッシュ扱いしない）。"""
        store = InMemoryDekStore()
        with tempfile.TemporaryDirectory() as tmpdir:
            fpath = os.path.join(tmpdir, "tampered_no_final.mesaenc")
            writer = EncryptedAudioWriter(fpath, ENV_PROD, store, chunk_seconds=3.0)
            writer.write_pcm(_make_pcm(6.5))
            writer.close(RecordingStatus.COMPLETED)

            with open(fpath, "rb") as fh:
                full_raw = fh.read()
            frames = _split_frames(full_raw)
            # frame 0 + frame 1 のみ残し、frame 1 のタグを 1 ビット改ざん
            no_final = bytearray(full_raw[:MESAENC_HEADER_SIZE] + frames[0][3] + frames[1][3])
            no_final[-1] ^= 0x01
            with open(fpath, "wb") as fh:
                fh.write(no_final)

            res = decrypt_and_verify_mesaenc_file(fpath, store, allow_incomplete_crash=True)
            self.assertEqual(res.status, ContainerStatus.TAMPERED)
            self.assertIsNone(res.pcm_data)

            # recover_crashed_mesaenc_file は改ざんファイルを変更しない
            orig_size = os.path.getsize(fpath)
            info = recover_crashed_mesaenc_file(fpath, store)
            self.assertEqual(info.status, ContainerStatus.TAMPERED)
            self.assertEqual(os.path.getsize(fpath), orig_size)


if __name__ == "__main__":
    unittest.main()
