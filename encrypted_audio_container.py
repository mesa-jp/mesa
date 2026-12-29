"""MeSA 暗号化音声コンテナ (`.mesaenc` Format v1) 読み書き・検証モジュール。

録音 PCM を約 3 秒チャンク単位でオンザフライ AES-256-GCM 暗号化して追記し、
ディスク（SSD）上に平文 `.wav` を 1 バイトも書き出さない構造を実現する。

【バイナリフォーマット (Format v1)】
1. 固定ヘッダ (48 バイト、リトルエンディアン `<4sHBB16sqIHH8s`):
   - `magic` (4B): `b"MSEN"`
   - `format_version` (uint16): `1`
   - `env_tag` (uint8): `1 = PROD`, `2 = TEST`
   - `header_flags` (uint8): `0` 固定（未知ビットは Fail-Closed 拒否）
   - `rec_id` (16B): UUIDv4 バイナリ（32 文字 hex で DEK ストアと 1 対 1 結合）
   - `created_utc_ms` (int64): 録音開始 UTC ミリ秒
   - `sample_rate` (uint32): `8000 / 12000 / 16000 / 24000 / 48000`
   - `channels` (uint16): `1 / 2`
   - `bits_per_sample` (uint16): `16` 固定
   - `nonce_prefix` (8B): 録音ごとの暗号論的乱数
   -> `header_hash = SHA-256(header_48_bytes)` (32B)

2. 暗号化フレーム（0..N 連番）:
   - `frame_seq` (uint32, `<I`): 0, 1, 2, ... の厳密連番
   - `frame_flags` (uint8, `B`): `bit0 (0x01) = is_final`, `bit1 (0x02) = is_interrupted`
     ※`is_interrupted=1` は `is_final=1` と同時指定（マイク切断・オーバーフロー等のアプリ生存中異常停止）のみ許可。
   - `ct_len` (uint32, `<I`): 暗号文バイト長 (`0 <= ct_len <= MAX_FRAME_PCM_BYTES`, `block_align` 倍数)
   - `ciphertext` (`ct_len` B): AES-256-GCM 暗号文
   - `tag` (16B): AES-256-GCM 認証タグ

   - Nonce (12B) = `nonce_prefix (8B) || struct.pack(">I", frame_seq)`
   - AAD (37B)   = `header_hash (32B) || struct.pack(">IB", frame_seq, frame_flags)`

【現実的な安全境界の注記】
- 本モジュールはディスク上の平文ゼロ化およびファイル単位 DEK 破棄を目的とし、
  `bytearray` に対するベストエフォートのゼロ埋めを提供する。
- OS スワップ・ハイバネーション・SSD 物理セル等の物理的完全消去は保証対象外。
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from enum import Enum
import hashlib
import hmac
import os
import secrets
import struct
import time
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from audio_provenance_validator import RecordingStatus
from recording_key_store import (
    ENV_PROD,
    ENV_TEST,
    RecordingKeyStore,
    RecordingKeyStoreError,
    generate_rec_id_hex,
    normalize_recording_env,
    validate_rec_id_hex,
)

MESAENC_EXTENSION = ".mesaenc"
MESAENC_MAGIC = b"MSEN"
MESAENC_FORMAT_VERSION = 1

MESAENC_HEADER_FORMAT = "<4sHBB16sqIHH8s"
MESAENC_HEADER_SIZE = struct.calcsize(MESAENC_HEADER_FORMAT)  # 48 bytes
if MESAENC_HEADER_SIZE != 48:  # pragma: no cover - static invariant
    raise RuntimeError(f"Unexpected header size: {MESAENC_HEADER_SIZE}")

MESAENC_FRAME_HEADER_FORMAT = "<IBI"
MESAENC_FRAME_HEADER_SIZE = struct.calcsize(MESAENC_FRAME_HEADER_FORMAT)  # 9 bytes
MESAENC_TAG_SIZE = 16
MESAENC_NONCE_PREFIX_SIZE = 8

ENV_TAG_PROD = 1
ENV_TAG_TEST = 2

ALLOWED_SAMPLE_RATES = (8000, 12000, 16000, 24000, 48000)
ALLOWED_CHANNELS = (1, 2)
ALLOWED_BITS_PER_SAMPLE = 16

FRAME_FLAG_IS_FINAL = 0x01
FRAME_FLAG_IS_INTERRUPTED = 0x02
FRAME_FLAG_ALLOWED_MASK = FRAME_FLAG_IS_FINAL | FRAME_FLAG_IS_INTERRUPTED

DEFAULT_CHUNK_SECONDS = 3.0
MAX_FRAME_PCM_BYTES = 2 * 1024 * 1024       # 2 MiB / frame
MAX_DECRYPTED_PCM_BYTES = 128 * 1024 * 1024  # 128 MiB (~68 min @ 16kHz 16-bit mono)
MAX_FRAME_SEQ = 0xFFFFFFFF


class ContainerStatus(str, Enum):
    """`.mesaenc` コンテナの検証・復号ステータス。"""

    VALID_COMPLETED = "VALID_COMPLETED"
    VALID_INTERRUPTED = "VALID_INTERRUPTED"
    INCOMPLETE_CRASH = "INCOMPLETE_CRASH"
    INCOMPLETE_EMPTY = "INCOMPLETE_EMPTY"
    TAMPERED = "TAMPERED"
    KEY_MISSING = "KEY_MISSING"
    KEY_STORE_ERROR = "KEY_STORE_ERROR"
    UNSUPPORTED_VERSION = "UNSUPPORTED_VERSION"
    INVALID_FORMAT = "INVALID_FORMAT"
    SIZE_EXCEEDED = "SIZE_EXCEEDED"


def secure_zero_bytearray(buf: Optional[bytearray]) -> None:
    """ベストエフォートで `bytearray` の内部バッファを 0 埋めしてクリアする。"""
    if buf is None or not isinstance(buf, bytearray):
        return
    n = len(buf)
    if n > 0:
        try:
            raw_ptr = ctypes.addressof((ctypes.c_char * n).from_buffer(buf))
            ctypes.memset(raw_ptr, 0, n)
        except Exception:
            for idx in range(n):
                buf[idx] = 0
    try:
        buf.clear()
    except BufferError:
        # 外部の NumPy ビュー等が一時的にエクスポート参照を保持している場合でも、
        # 上記の memset(0) による中身ゼロ埋めは完了済みのため例外で落とさない。
        pass


def _env_to_tag(env: str) -> int:
    norm = normalize_recording_env(env)
    return ENV_TAG_PROD if norm == ENV_PROD else ENV_TAG_TEST


def _tag_to_env(env_tag: int) -> Optional[str]:
    if env_tag == ENV_TAG_PROD:
        return ENV_PROD
    if env_tag == ENV_TAG_TEST:
        return ENV_TEST
    return None


def _build_nonce(nonce_prefix: bytes, frame_seq: int) -> bytes:
    return nonce_prefix + struct.pack(">I", frame_seq)


def _build_aad(header_hash: bytes, frame_seq: int, frame_flags: int) -> bytes:
    return header_hash + struct.pack(">IB", frame_seq, frame_flags)


@dataclass(frozen=True)
class MesaEncHeader:
    """`.mesaenc` 固定ヘッダ (48B) の解析結果。"""

    format_version: int
    env: str
    header_flags: int
    rec_id: str
    created_utc_ms: int
    sample_rate: int
    channels: int
    bits_per_sample: int
    nonce_prefix: bytes
    header_hash: bytes

    @property
    def block_align(self) -> int:
        return self.channels * (self.bits_per_sample // 8)

    @property
    def bytes_per_second(self) -> int:
        return self.sample_rate * self.block_align


@dataclass
class DecryptResult:
    """`.mesaenc` の復号・検証結果。"""

    status: ContainerStatus
    header: Optional[MesaEncHeader] = None
    pcm_data: Optional[bytearray] = None
    frame_count: int = 0
    recording_status: RecordingStatus = RecordingStatus.UNKNOWN
    truncated_tail_bytes: int = 0
    valid_byte_end: int = 0
    duration_sec: float = 0.0
    reason: str = ""

    @property
    def is_valid_complete(self) -> bool:
        return self.status in (ContainerStatus.VALID_COMPLETED, ContainerStatus.VALID_INTERRUPTED)

    def clear_pcm(self) -> None:
        """復号済み平文 PCM バッファをベストエフォートで 0 埋め解放する。"""
        if self.pcm_data is not None:
            secure_zero_bytearray(self.pcm_data)
            self.pcm_data = None


@dataclass(frozen=True)
class ContainerInspection:
    """平文 PCM をメモリ上に保持せずに返すコンテナ検証サマリ。"""

    status: ContainerStatus
    header: Optional[MesaEncHeader] = None
    frame_count: int = 0
    total_pcm_bytes: int = 0
    recording_status: RecordingStatus = RecordingStatus.UNKNOWN
    truncated_tail_bytes: int = 0
    valid_byte_end: int = 0
    duration_sec: float = 0.0
    reason: str = ""


def parse_mesaenc_header(raw_header: bytes) -> tuple[Optional[MesaEncHeader], Optional[ContainerStatus], str]:
    """先頭 48 バイトから `.mesaenc` ヘッダを検証・解析する（復号不要の高速検査）。"""
    if not isinstance(raw_header, (bytes, bytearray, memoryview)):
        return None, ContainerStatus.INVALID_FORMAT, "ヘッダがバイナリではありません。"
    raw = bytes(raw_header[:MESAENC_HEADER_SIZE])
    if len(raw) < MESAENC_HEADER_SIZE:
        return None, ContainerStatus.INVALID_FORMAT, f"ヘッダ長不足 ({len(raw)}B < 48B)。"

    (
        magic,
        format_version,
        env_tag,
        header_flags,
        rec_id_bytes,
        created_utc_ms,
        sample_rate,
        channels,
        bits_per_sample,
        nonce_prefix,
    ) = struct.unpack(MESAENC_HEADER_FORMAT, raw)

    if magic != MESAENC_MAGIC:
        return None, ContainerStatus.INVALID_FORMAT, "マジックバイト (MSEN) が一致しません。"

    if format_version != MESAENC_FORMAT_VERSION:
        return (
            None,
            ContainerStatus.UNSUPPORTED_VERSION,
            f"未対応のコンテナバージョンです: v{format_version}",
        )

    if header_flags != 0:
        return (
            None,
            ContainerStatus.UNSUPPORTED_VERSION,
            f"未知のヘッダフラグが設定されています: 0x{header_flags:02x}",
        )

    env = _tag_to_env(env_tag)
    if env is None:
        return None, ContainerStatus.INVALID_FORMAT, f"不正な環境タグです: {env_tag}"

    if created_utc_ms < 0:
        return None, ContainerStatus.INVALID_FORMAT, "作成時刻が負の値です。"

    if sample_rate not in ALLOWED_SAMPLE_RATES:
        return None, ContainerStatus.INVALID_FORMAT, f"未対応のサンプルレートです: {sample_rate}"

    if channels not in ALLOWED_CHANNELS:
        return None, ContainerStatus.INVALID_FORMAT, f"未対応のチャンネル数です: {channels}"

    if bits_per_sample != ALLOWED_BITS_PER_SAMPLE:
        return None, ContainerStatus.INVALID_FORMAT, f"未対応のビット深度です: {bits_per_sample}"

    header = MesaEncHeader(
        format_version=format_version,
        env=env,
        header_flags=header_flags,
        rec_id=rec_id_bytes.hex(),
        created_utc_ms=created_utc_ms,
        sample_rate=sample_rate,
        channels=channels,
        bits_per_sample=bits_per_sample,
        nonce_prefix=nonce_prefix,
        header_hash=hashlib.sha256(raw).digest(),
    )
    return header, None, ""


def parse_mesaenc_header_file(filepath: str) -> tuple[Optional[MesaEncHeader], Optional[ContainerStatus], str]:
    """ファイル先頭 48 バイトのみを読み込んで `.mesaenc` ヘッダを解析する。"""
    try:
        with open(filepath, "rb") as fh:
            raw = fh.read(MESAENC_HEADER_SIZE)
    except OSError as exc:
        return None, ContainerStatus.INVALID_FORMAT, f"ファイル読み取りエラー: {exc}"
    return parse_mesaenc_header(raw)


def _remove_file_with_retry(filepath: str, retries: int = 5, delay_sec: float = 0.05) -> bool:
    for attempt in range(retries):
        try:
            if not os.path.exists(filepath):
                return True
            os.remove(filepath)
            return True
        except OSError:
            if attempt + 1 < retries:
                time.sleep(delay_sec)
    return not os.path.exists(filepath)


class EncryptedAudioWriter:
    """録音 PCM をチャンク単位でオンザフライ AES-256-GCM 暗号化して `.mesaenc` へ追記するライター。

    重要:
    - 録音開始時に `key_store.create_key()` で一意な DEK を発行し、ファイル作成失敗時は DEK をロールバック削除する。
    - 呼び出し側はリアルタイム音声コールバックから直接呼ばず、専用ライタースレッドから `write_pcm()` を呼ぶこと。
    """

    def __init__(
        self,
        filepath: str,
        env: str,
        key_store: RecordingKeyStore,
        *,
        sample_rate: int = 16000,
        channels: int = 1,
        chunk_seconds: float = DEFAULT_CHUNK_SECONDS,
        rec_id: Optional[str] = None,
        created_utc_ms: Optional[int] = None,
    ) -> None:
        if sample_rate not in ALLOWED_SAMPLE_RATES:
            raise ValueError(f"未対応のサンプルレートです: {sample_rate}")
        if channels not in ALLOWED_CHANNELS:
            raise ValueError(f"未対応のチャンネル数です: {channels}")
        if not isinstance(chunk_seconds, (int, float)) or isinstance(chunk_seconds, bool) or chunk_seconds <= 0:
            raise ValueError("chunk_seconds は正の数値である必要があります。")

        self.filepath = filepath
        self.env = normalize_recording_env(env)
        self._key_store = key_store
        self.sample_rate = sample_rate
        self.channels = channels
        self.bits_per_sample = ALLOWED_BITS_PER_SAMPLE
        self.block_align = channels * (self.bits_per_sample // 8)
        self.rec_id = generate_rec_id_hex() if rec_id is None else validate_rec_id_hex(rec_id)
        self.created_utc_ms = int(time.time() * 1000) if created_utc_ms is None else created_utc_ms
        if type(self.created_utc_ms) is not int or self.created_utc_ms < 0:
            raise ValueError("created_utc_ms は 0 以上の整数である必要があります。")

        raw_chunk_bytes = int(round(sample_rate * self.block_align * float(chunk_seconds)))
        raw_chunk_bytes = max(self.block_align, (raw_chunk_bytes // self.block_align) * self.block_align)
        self._chunk_bytes = min(raw_chunk_bytes, MAX_FRAME_PCM_BYTES - (MAX_FRAME_PCM_BYTES % self.block_align))

        self._pending_pcm = bytearray()
        self._frame_seq = 0
        self._total_pcm_bytes = 0
        self._closed = False
        self._aborted = False
        self._fh = None
        self._dek_buf: Optional[bytearray] = None
        self._aesgcm: Optional[AESGCM] = None

        # 1. DEK を先に永続化（読み戻し検証込み）
        key_record = self._key_store.create_key(
            self.rec_id,
            self.env,
            created_utc_ms=self.created_utc_ms,
        )

        # 2. ヘッダ構築＆ファイル作成（失敗時は DEK を確実にロールバック削除）
        try:
            self._dek_buf = bytearray(key_record.dek)
            self._aesgcm = AESGCM(bytes(self._dek_buf))
            nonce_prefix = secrets.token_bytes(MESAENC_NONCE_PREFIX_SIZE)
            raw_header = struct.pack(
                MESAENC_HEADER_FORMAT,
                MESAENC_MAGIC,
                MESAENC_FORMAT_VERSION,
                _env_to_tag(self.env),
                0,  # header_flags
                bytes.fromhex(self.rec_id),
                self.created_utc_ms,
                self.sample_rate,
                self.channels,
                self.bits_per_sample,
                nonce_prefix,
            )
            self.header = MesaEncHeader(
                format_version=MESAENC_FORMAT_VERSION,
                env=self.env,
                header_flags=0,
                rec_id=self.rec_id,
                created_utc_ms=self.created_utc_ms,
                sample_rate=self.sample_rate,
                channels=self.channels,
                bits_per_sample=self.bits_per_sample,
                nonce_prefix=nonce_prefix,
                header_hash=hashlib.sha256(raw_header).digest(),
            )

            parent_dir = os.path.dirname(os.path.abspath(self.filepath))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            self._fh = open(self.filepath, "wb")
            self._fh.write(raw_header)
            self._fh.flush()
        except Exception:
            self._cleanup_sensitive_memory()
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
            _remove_file_with_retry(self.filepath)
            try:
                self._key_store.delete_key(self.rec_id)
            except Exception:
                pass
            raise

    @property
    def frame_count(self) -> int:
        return self._frame_seq

    @property
    def total_pcm_bytes(self) -> int:
        return self._total_pcm_bytes

    def _cleanup_sensitive_memory(self) -> None:
        secure_zero_bytearray(self._pending_pcm)
        if self._dek_buf is not None:
            secure_zero_bytearray(self._dek_buf)
            self._dek_buf = None
        self._aesgcm = None

    def _write_encrypted_frame(self, plaintext: bytearray, frame_flags: int) -> None:
        if self._fh is None or self._aesgcm is None:
            raise RuntimeError("EncryptedAudioWriter は既にクローズされています。")
        if self._frame_seq > MAX_FRAME_SEQ:
            raise OverflowError("フレーム連番が上限 (uint32) を超えました。")
        if len(plaintext) > MAX_FRAME_PCM_BYTES:
            raise ValueError(f"フレームサイズが上限を超えています: {len(plaintext)}B")
        if len(plaintext) % self.block_align != 0:
            raise ValueError(
                f"PCM バイト長 ({len(plaintext)}) が block_align ({self.block_align}) の倍数ではありません。"
            )

        nonce = _build_nonce(self.header.nonce_prefix, self._frame_seq)
        aad = _build_aad(self.header.header_hash, self._frame_seq, frame_flags)
        ct_and_tag = self._aesgcm.encrypt(nonce, bytes(plaintext), aad)
        ct_len = len(plaintext)
        if len(ct_and_tag) != ct_len + MESAENC_TAG_SIZE:  # pragma: no cover - AES-GCM invariant
            raise RuntimeError("AES-GCM 出力長が想定と一致しません。")

        frame_hdr = struct.pack(MESAENC_FRAME_HEADER_FORMAT, self._frame_seq, frame_flags, ct_len)
        self._fh.write(frame_hdr)
        self._fh.write(ct_and_tag)
        self._fh.flush()

        self._frame_seq += 1
        self._total_pcm_bytes += ct_len

    def write_pcm(self, pcm_bytes: bytes | bytearray | memoryview) -> int:
        """平文 PCM をバッファへ追加し、チャンク閾値に達した分を暗号化追記する。

        Returns:
            この呼び出しでディスクへ暗号化追記したフレーム数。
        """
        if self._closed or self._aborted:
            raise RuntimeError("クローズまたは中断済みの EncryptedAudioWriter には書き込めません。")
        if not pcm_bytes:
            return 0
        if len(pcm_bytes) % self.block_align != 0:
            raise ValueError(
                f"PCM チャンク長 ({len(pcm_bytes)}) が block_align ({self.block_align}) の倍数ではありません。"
            )

        self._pending_pcm.extend(pcm_bytes)
        flushed_frames = 0
        while len(self._pending_pcm) >= self._chunk_bytes:
            chunk = bytearray(self._pending_pcm[:self._chunk_bytes])
            # 先頭をゼロ埋めしてから詰める
            self._pending_pcm[:self._chunk_bytes] = bytes(self._chunk_bytes)
            del self._pending_pcm[:self._chunk_bytes]
            try:
                self._write_encrypted_frame(chunk, frame_flags=0)
                flushed_frames += 1
            finally:
                secure_zero_bytearray(chunk)
        return flushed_frames

    def close(self, rec_status: RecordingStatus = RecordingStatus.COMPLETED) -> MesaEncHeader:
        """残余 PCM を終端認証フレーム (`is_final=1`) として暗号化追記し、`fsync` して閉じる。"""
        if self._aborted:
            raise RuntimeError("abort() 済みの EncryptedAudioWriter は close() できません。")
        if self._closed:
            return self.header

        if rec_status not in (RecordingStatus.COMPLETED, RecordingStatus.INTERRUPTED):
            raise ValueError(f"終端ステータスは COMPLETED または INTERRUPTED である必要があります: {rec_status!r}")

        try:
            # 念のため残余バッファが単一フレーム上限を超える場合は中間フレームへ分割
            max_aligned = MAX_FRAME_PCM_BYTES - (MAX_FRAME_PCM_BYTES % self.block_align)
            while len(self._pending_pcm) > max_aligned:
                chunk = bytearray(self._pending_pcm[:max_aligned])
                self._pending_pcm[:max_aligned] = bytes(max_aligned)
                del self._pending_pcm[:max_aligned]
                try:
                    self._write_encrypted_frame(chunk, frame_flags=0)
                finally:
                    secure_zero_bytearray(chunk)

            final_flags = FRAME_FLAG_IS_FINAL
            if rec_status == RecordingStatus.INTERRUPTED:
                final_flags |= FRAME_FLAG_IS_INTERRUPTED

            final_chunk = bytearray(self._pending_pcm)
            secure_zero_bytearray(self._pending_pcm)
            try:
                self._write_encrypted_frame(final_chunk, frame_flags=final_flags)
            finally:
                secure_zero_bytearray(final_chunk)

            if self._fh is not None:
                self._fh.flush()
                os.fsync(self._fh.fileno())
                self._fh.close()
                self._fh = None
            self._closed = True
            return self.header
        finally:
            if self._closed:
                self._cleanup_sensitive_memory()

    def close_without_final(self) -> None:
        """書き込み障害時などに終端フレーム (is_final=1) を偽装せず安全にクローズする。

        既にフラッシュ済みの認証済みフレームと DEK は保全し、メモリ上の平文・DEK コピーのみ解放する。
        """
        if self._closed or self._aborted:
            return
        self._closed = True
        try:
            if self._fh is not None:
                try:
                    self._fh.flush()
                except Exception:
                    pass
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
        finally:
            self._cleanup_sensitive_memory()

    def abort(self) -> None:
        """録音を中止し、書きかけファイルと発行済み DEK を即座に破棄する。"""
        if self._aborted:
            return
        self._aborted = True
        self._closed = True
        try:
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
                self._fh = None
        finally:
            self._cleanup_sensitive_memory()

        _remove_file_with_retry(self.filepath)
        try:
            self._key_store.delete_key(self.rec_id)
        except Exception:
            pass

    def __enter__(self) -> "EncryptedAudioWriter":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if not self._closed and not self._aborted:
            if exc_type is not None:
                self.abort()
            else:
                self.close(RecordingStatus.COMPLETED)


def _verify_and_optionally_collect(
    raw_bytes: bytes | bytearray | memoryview,
    key_store: RecordingKeyStore,
    *,
    allow_incomplete_crash: bool = False,
    max_pcm_bytes: int = MAX_DECRYPTED_PCM_BYTES,
    collect_pcm: bool = True,
) -> tuple[DecryptResult, int]:
    """メモリ上の `.mesaenc` バイナリを全フレーム厳格検証し、必要に応じて平文 PCM を収集する。"""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        return (
            DecryptResult(status=ContainerStatus.INVALID_FORMAT, reason="入力がバイナリではありません。"),
            0,
        )

    mv = memoryview(raw_bytes)
    total_len = len(mv)
    header, err_status, err_reason = parse_mesaenc_header(mv)
    if err_status is not None or header is None:
        return DecryptResult(status=err_status or ContainerStatus.INVALID_FORMAT, reason=err_reason), 0

    try:
        key_record = key_store.get_key(header.rec_id)
    except RecordingKeyStoreError as exc:
        return (
            DecryptResult(
                status=ContainerStatus.KEY_STORE_ERROR,
                header=header,
                reason=f"DEK ストア読み取りエラー: {exc}",
            ),
            0,
        )

    if key_record is None:
        return (
            DecryptResult(
                status=ContainerStatus.KEY_MISSING,
                header=header,
                reason="対応する復号鍵 (DEK) が見つかりません。",
            ),
            0,
        )

    # ヘッダと DEK レコードの環境・ID の厳密照合（すり替え・環境改ざん防止）
    if not hmac.compare_digest(header.rec_id, key_record.rec_id):
        return (
            DecryptResult(
                status=ContainerStatus.TAMPERED,
                header=header,
                reason="ヘッダの rec_id と DEK レコードの rec_id が一致しません。",
            ),
            0,
        )
    if header.env != key_record.env:
        return (
            DecryptResult(
                status=ContainerStatus.TAMPERED,
                header=header,
                reason=f"ヘッダ環境 ({header.env}) と DEK 環境 ({key_record.env}) が不一致です。",
            ),
            0,
        )

    aesgcm = AESGCM(key_record.dek)
    pcm_out = bytearray() if collect_pcm else None
    total_pcm_bytes = 0
    offset = MESAENC_HEADER_SIZE
    expected_seq = 0
    block_align = header.block_align
    saw_final = False
    final_interrupted = False
    truncated_tail_bytes = 0

    try:
        while offset < total_len:
            remaining = total_len - offset

            if saw_final:
                # is_final=1 到達後に 1 バイトでも余剰データがあれば無条件で改ざん
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"終端フレーム後に余剰バイト ({remaining}B) が存在します。",
                    ),
                    0,
                )

            if remaining < MESAENC_FRAME_HEADER_SIZE:
                # 終端未到達かつフレームヘッダ途中で切れている → クラッシュ時の部分書き込み
                truncated_tail_bytes = remaining
                break

            frame_seq, frame_flags, ct_len = struct.unpack(
                MESAENC_FRAME_HEADER_FORMAT,
                mv[offset:offset + MESAENC_FRAME_HEADER_SIZE],
            )

            # フレームヘッダ構造の厳格検証
            if frame_seq != expected_seq:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"フレーム連番不一致 (expected={expected_seq}, actual={frame_seq})。",
                    ),
                    0,
                )

            if (frame_flags & ~FRAME_FLAG_ALLOWED_MASK) != 0:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"未知のフレームフラグが設定されています: 0x{frame_flags:02x}",
                    ),
                    0,
                )

            is_final = bool(frame_flags & FRAME_FLAG_IS_FINAL)
            is_interrupted = bool(frame_flags & FRAME_FLAG_IS_INTERRUPTED)
            if is_interrupted and not is_final:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason="非終端フレームに is_interrupted フラグが設定されています。",
                    ),
                    0,
                )

            if ct_len > MAX_FRAME_PCM_BYTES:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"フレーム暗号文長が上限を超えています: {ct_len}B",
                    ),
                    0,
                )

            if ct_len % block_align != 0:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"フレーム暗号文長 ({ct_len}B) が block_align ({block_align}) の倍数ではありません。",
                    ),
                    0,
                )

            frame_total_size = MESAENC_FRAME_HEADER_SIZE + ct_len + MESAENC_TAG_SIZE
            if remaining < frame_total_size:
                # 暗号文または認証タグの途中で切れている → クラッシュ時の部分書き込み
                truncated_tail_bytes = remaining
                break

            if total_pcm_bytes + ct_len > max_pcm_bytes:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.SIZE_EXCEEDED,
                        header=header,
                        reason=f"復号 PCM サイズが安全上限 ({max_pcm_bytes}B) を超過しました。",
                    ),
                    0,
                )

            ct_start = offset + MESAENC_FRAME_HEADER_SIZE
            ct_end = ct_start + ct_len + MESAENC_TAG_SIZE
            nonce = _build_nonce(header.nonce_prefix, frame_seq)
            aad = _build_aad(header.header_hash, frame_seq, frame_flags)

            try:
                plain_chunk = aesgcm.decrypt(nonce, bytes(mv[ct_start:ct_end]), aad)
            except InvalidTag:
                if pcm_out is not None:
                    secure_zero_bytearray(pcm_out)
                return (
                    DecryptResult(
                        status=ContainerStatus.TAMPERED,
                        header=header,
                        reason=f"フレーム {frame_seq} の AES-GCM 認証タグ検証に失敗しました。",
                    ),
                    0,
                )

            if pcm_out is not None:
                pcm_out.extend(plain_chunk)
            else:
                # 検査専用モードでも一時平文参照を速やかに解放
                del plain_chunk

            total_pcm_bytes += ct_len
            offset = ct_end
            expected_seq += 1

            if is_final:
                saw_final = True
                final_interrupted = is_interrupted

        valid_byte_end = offset
        duration_sec = (
            total_pcm_bytes / float(header.bytes_per_second)
            if header.bytes_per_second > 0
            else 0.0
        )

        if saw_final:
            status = (
                ContainerStatus.VALID_INTERRUPTED
                if final_interrupted
                else ContainerStatus.VALID_COMPLETED
            )
            rec_status = (
                RecordingStatus.INTERRUPTED
                if final_interrupted
                else RecordingStatus.COMPLETED
            )
            return (
                DecryptResult(
                    status=status,
                    header=header,
                    pcm_data=pcm_out,
                    frame_count=expected_seq,
                    recording_status=rec_status,
                    truncated_tail_bytes=0,
                    valid_byte_end=valid_byte_end,
                    duration_sec=duration_sec,
                    reason="",
                ),
                total_pcm_bytes,
            )

        # 終端フレーム未到達（クラッシュ中断）
        if expected_seq == 0:
            if pcm_out is not None:
                secure_zero_bytearray(pcm_out)
            return (
                DecryptResult(
                    status=ContainerStatus.INCOMPLETE_EMPTY,
                    header=header,
                    pcm_data=None,
                    frame_count=0,
                    recording_status=RecordingStatus.INTERRUPTED,
                    truncated_tail_bytes=truncated_tail_bytes,
                    valid_byte_end=valid_byte_end,
                    duration_sec=0.0,
                    reason="有効な音声フレームが 1 件も存在しません（録音開始直後の異常終了）。",
                ),
                0,
            )

        if not allow_incomplete_crash:
            if pcm_out is not None:
                secure_zero_bytearray(pcm_out)
            return (
                DecryptResult(
                    status=ContainerStatus.INCOMPLETE_CRASH,
                    header=header,
                    pcm_data=None,
                    frame_count=expected_seq,
                    recording_status=RecordingStatus.INTERRUPTED,
                    truncated_tail_bytes=truncated_tail_bytes,
                    valid_byte_end=valid_byte_end,
                    duration_sec=duration_sec,
                    reason="終端フレーム (is_final=1) が存在しないクラッシュ中断ファイルです。",
                ),
                total_pcm_bytes,
            )

        return (
            DecryptResult(
                status=ContainerStatus.INCOMPLETE_CRASH,
                header=header,
                pcm_data=pcm_out,
                frame_count=expected_seq,
                recording_status=RecordingStatus.INTERRUPTED,
                truncated_tail_bytes=truncated_tail_bytes,
                valid_byte_end=valid_byte_end,
                duration_sec=duration_sec,
                reason=(
                    f"終端フレーム未到達のクラッシュ中断ファイルです"
                    f"（正常認証済み {expected_seq} フレーム / 末尾未完了 {truncated_tail_bytes}B）。"
                ),
            ),
            total_pcm_bytes,
        )
    except Exception:
        if pcm_out is not None:
            secure_zero_bytearray(pcm_out)
        raise


def decrypt_and_verify_mesaenc(
    raw_bytes: bytes | bytearray | memoryview,
    key_store: RecordingKeyStore,
    *,
    allow_incomplete_crash: bool = False,
    max_pcm_bytes: int = MAX_DECRYPTED_PCM_BYTES,
) -> DecryptResult:
    """メモリ上の `.mesaenc` バイナリを完全検証・復号して `DecryptResult` を返す。"""
    result, _ = _verify_and_optionally_collect(
        raw_bytes,
        key_store,
        allow_incomplete_crash=allow_incomplete_crash,
        max_pcm_bytes=max_pcm_bytes,
        collect_pcm=True,
    )
    return result


def decrypt_and_verify_mesaenc_file(
    filepath: str,
    key_store: RecordingKeyStore,
    *,
    allow_incomplete_crash: bool = False,
    max_pcm_bytes: int = MAX_DECRYPTED_PCM_BYTES,
) -> DecryptResult:
    """`.mesaenc` ファイルを読み込み、完全検証・復号して `DecryptResult` を返す。"""
    try:
        # 暗号文 + ヘッダ + フレームオーバーヘッドの現実的なファイルサイズ上限ガード
        file_size = os.path.getsize(filepath)
        max_file_bytes = max_pcm_bytes + (max_pcm_bytes // 1024) * 32 + 1024 * 1024
        if file_size > max_file_bytes:
            return DecryptResult(
                status=ContainerStatus.SIZE_EXCEEDED,
                reason=f"ファイルサイズ ({file_size}B) が安全上限を超過しています。",
            )
        with open(filepath, "rb") as fh:
            raw_bytes = fh.read()
    except OSError as exc:
        return DecryptResult(
            status=ContainerStatus.INVALID_FORMAT,
            reason=f"ファイル読み取りエラー: {exc}",
        )

    return decrypt_and_verify_mesaenc(
        raw_bytes,
        key_store,
        allow_incomplete_crash=allow_incomplete_crash,
        max_pcm_bytes=max_pcm_bytes,
    )


def inspect_mesaenc_file(
    filepath: str,
    key_store: RecordingKeyStore,
    *,
    max_pcm_bytes: int = MAX_DECRYPTED_PCM_BYTES,
) -> ContainerInspection:
    """`.mesaenc` ファイルを全フレーム暗号検証し、平文 PCM を保持せずにメタデータと状態を返す。"""
    try:
        file_size = os.path.getsize(filepath)
        max_file_bytes = max_pcm_bytes + (max_pcm_bytes // 1024) * 32 + 1024 * 1024
        if file_size > max_file_bytes:
            return ContainerInspection(
                status=ContainerStatus.SIZE_EXCEEDED,
                reason=f"ファイルサイズ ({file_size}B) が安全上限を超過しています。",
            )
        with open(filepath, "rb") as fh:
            raw_bytes = fh.read()
    except OSError as exc:
        return ContainerInspection(
            status=ContainerStatus.INVALID_FORMAT,
            reason=f"ファイル読み取りエラー: {exc}",
        )

    res, total_pcm_bytes = _verify_and_optionally_collect(
        raw_bytes,
        key_store,
        allow_incomplete_crash=True,
        max_pcm_bytes=max_pcm_bytes,
        collect_pcm=False,
    )
    return ContainerInspection(
        status=res.status,
        header=res.header,
        frame_count=res.frame_count,
        total_pcm_bytes=total_pcm_bytes,
        recording_status=res.recording_status,
        truncated_tail_bytes=res.truncated_tail_bytes,
        valid_byte_end=res.valid_byte_end,
        duration_sec=res.duration_sec,
        reason=res.reason,
    )


def recover_crashed_mesaenc_file(
    filepath: str,
    key_store: RecordingKeyStore,
    *,
    max_pcm_bytes: int = MAX_DECRYPTED_PCM_BYTES,
) -> ContainerInspection:
    """クラッシュ中断した `.mesaenc` ファイルを検証し、末尾の未完了書きかけバイトのみ安全に切り詰める。

    - 全認証済みフレームが正常で `status == INCOMPLETE_CRASH` の場合のみ、`valid_byte_end` へ切り詰める。
    - 偽の `is_final=1` フレームは生成しない（`[復旧]` 状態が改ざんなく維持される）。
    - 改ざん (`TAMPERED`)・鍵不在 (`KEY_MISSING`) 等に対してはファイルを一切変更しない。
    """
    info = inspect_mesaenc_file(filepath, key_store, max_pcm_bytes=max_pcm_bytes)
    if (
        info.status == ContainerStatus.INCOMPLETE_CRASH
        and info.frame_count >= 1
        and info.truncated_tail_bytes > 0
        and info.valid_byte_end >= MESAENC_HEADER_SIZE
    ):
        with open(filepath, "r+b") as fh:
            fh.truncate(info.valid_byte_end)
            fh.flush()
            os.fsync(fh.fileno())
        return inspect_mesaenc_file(filepath, key_store, max_pcm_bytes=max_pcm_bytes)
    return info
