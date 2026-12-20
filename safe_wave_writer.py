"""
MeSA SafeWaveWriter モジュール (v5.1 確定仕様準拠)
標準ライブラリ（struct / os / wave / hashlib / hmac / uuid / time）のみを用いた安全な WAV ファイルライター

【特徴】
1. 完全寛容型（非LGPL）：soundfile / libsndfile に一切依存せず、標準ライブラリのみで構成。
2. ストリーミングハッシュ計算：PCM フレーム書き込みと同時に PCM 全体の SHA-256 を逐次計算。
3. 署名付き MESA チャンク追記：close 時に鍵情報と環境タグが指定されている場合、末尾 120 バイトの MESA チャンクを付与。
4. 異常終了・中断耐性：録音途中で異常終了した場合でも、MESA チャンクを破壊せず、PCM データを正確に復旧するヘッダ修復機能を提供。
5. 形式限定の安全修復：MeSA 生成形式に一致することを確認したファイルのみを修復し、非 MeSA 形式ファイルは保全。
"""

import os
import struct
import wave
import hashlib
import hmac
import uuid
import time
from typing import Optional, Union
from enum import IntEnum

# MESA チャンク定数 (v5.2 確定仕様)
MESA_FOURCC = b"mesa"
MESA_PAYLOAD_SIZE = 112
MESA_TOTAL_CHUNK_LEN = 120

# MESA v1 形式 (既存互換用)
MESA_V1_PAYLOAD_FORMAT = "<4sHH8s16sqIHH32s32s"
MESA_V1_HEADER_FORMAT = "<4sHH8s16sqIHH32s"

# MESA v2 形式 (v5.2 確定仕様)
# 4s: Magic (4)
# H : Version = 2 (2)
# B : OriginEnv (1) [1=PROD, 2=TEST]
# B : RecordingStatus (1) [0=UNKNOWN, 1=COMPLETED, 2=INTERRUPTED]
# 8s: KeyID (8)
# 16s: RecordingUUID (16)
# q : TimestampUTC (8)
# I : SampleRate (4)
# H : Channels (2)
# H : BitsPerSample (2)
# 32s: PcmDataSHA256 (32)
# --- Header 80 bytes ---
# 32s: HMACSignature (32)
# --- Payload 112 bytes ---
MESA_V2_PAYLOAD_FORMAT = "<4sHBB8s16sqIHH32s32s"
MESA_V2_HEADER_FORMAT = "<4sHBB8s16sqIHH32s"

# 後方互換用エイリアス
MESA_PAYLOAD_FORMAT = MESA_V2_PAYLOAD_FORMAT
MESA_HEADER_FORMAT = MESA_V2_HEADER_FORMAT


class RecordingStatus(IntEnum):
    """MESA v2 録音終了状態 (0: 未確定/不明, 1: 正常終了, 2: 中断/異常終了)"""
    UNKNOWN = 0
    COMPLETED = 1
    INTERRUPTED = 2


class SafeWaveWriter:
    """PCM 16-bit WAV ファイルを安全に書き出し、MESA チャンクを追記するライター"""

    def __init__(self, filepath: str, samplerate: int = 16000, channels: int = 1, sampwidth: int = 2):
        self.filepath = filepath
        self.samplerate = samplerate
        self.channels = channels
        self.sampwidth = sampwidth
        self.bytes_written = 0
        self._is_closed = False
        self._pcm_hasher = hashlib.sha256()

        # バイナリ書き込みモードで新規作成
        self.file = open(filepath, "wb")
        # 初期ヘッダ（データ長0）を書き込み
        self._write_header(0)

    def _write_header(self, data_size: int, extra_chunk_size: int = 0):
        """RIFF WAVE ヘッダ（先頭44バイト）を書き込み"""
        self.file.seek(0)
        byterate = self.samplerate * self.channels * self.sampwidth
        blockalign = self.channels * self.sampwidth
        riff_size = 36 + data_size + extra_chunk_size
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            riff_size,
            b"WAVE",
            b"fmt ",
            16,              # Subchunk1Size for PCM
            1,               # AudioFormat 1 = PCM
            self.channels,
            self.samplerate,
            byterate,
            blockalign,
            self.sampwidth * 8,  # BitsPerSample
            b"data",
            data_size,
        )
        self.file.write(header)

    def write_frames(self, data: bytes):
        """PCM フレームバイト列を追記し、ストリーミングハッシュとヘッダを更新"""
        if self._is_closed or not data:
            return
        if 36 + self.bytes_written + len(data) + MESA_TOTAL_CHUNK_LEN > 0xFFFFFFFF:
            raise OverflowError("WAV ファイルサイズが 4 GiB 上限を超過するため追記できません。")
        self.file.seek(44 + self.bytes_written)
        self.file.write(data)
        self.bytes_written += len(data)
        self._pcm_hasher.update(data)
        # ヘッダサイズを暫定更新
        self._write_header(self.bytes_written)
        self.file.flush()

    def close(
        self,
        env: Optional[str] = None,
        key_info: Optional[dict] = None,
        rec_status: Union[RecordingStatus, int] = RecordingStatus.UNKNOWN,
    ):
        """
        ヘッダを確定し、鍵情報が存在する場合は末尾に MESA チャンク（120B）を追記してクローズ。
        鍵情報がない、または鍵障害時は MESA チャンクを付与せず標準 WAV として保存。

        :param env: 録音環境 ("PRODUCTION" または "TEST")
        :param key_info: HMACキーおよびKeyID辞書 {"hmac_key": ..., "key_id": ...}
            - key_id の正規形式: KeyringVaultManager が生成する SHA-256 ダイジェスト先頭16文字の16進文字列。
            - MESAチャンク内の KeyID フィールドは 8バイトバイナリ (<8s) で格納される。
            - 正規形式の16進文字列は bytes.fromhex() により 8バイトバイナリに変換される。
            - 既存互換性およびテスト容易性のため、8バイトの bytes 形式も受け入れている。
        """
        if self._is_closed or not self.file or self.file.closed:
            return

        extra_chunk_size = 0

        try:
            # MESA チャンクの署名と追記 (PROD または TEST で鍵が有効な場合)
            if env and key_info and isinstance(key_info, dict):
                raw_key = key_info.get("hmac_key")
                raw_key_id = key_info.get("key_id")

                if raw_key and raw_key_id:
                    # キーのバイト列化
                    if isinstance(raw_key, str):
                        hmac_key_bytes = bytes.fromhex(raw_key) if len(raw_key) == 64 else raw_key.encode("utf-8")
                    else:
                        hmac_key_bytes = raw_key

                    # KeyIDの正規化とバイト列化:
                    # - Keyring正規形式: SHA-256ダイジェスト先頭16文字の16進文字列 (8バイトバイナリ相当)
                    #   -> bytes.fromhex() により8バイトバイナリに変換
                    # - 既存互換形式: bytes 形式 (直接8バイト指定) も受け入れ
                    # - MESAチャンク内のKeyID格納フィールドは 8バイトバイナリ (<8s)
                    if isinstance(raw_key_id, str):
                        key_id_bytes = bytes.fromhex(raw_key_id) if len(raw_key_id) == 16 else raw_key_id.encode("utf-8")[:8]
                    else:
                        key_id_bytes = raw_key_id[:8]

                    # MESAチャンクヘッダ用に8バイトバイナリに揃える
                    key_id_8 = key_id_bytes.ljust(8, b"\x00")[:8]
                    clean_env = str(env).strip().upper() if env else ""
                    if clean_env in ("PRODUCTION", "PROD"):
                        env_tag = 1
                    elif clean_env == "TEST":
                        env_tag = 2
                    else:
                        raise ValueError(f"無効な環境指定です。PRODUCTION または TEST のみ許可されます: {env}")
                    pcm_sha256 = self._pcm_hasher.digest()
                    rec_uuid = uuid.uuid4().bytes
                    ts_utc = int(time.time() * 1000)
                    bits_per_sample = self.sampwidth * 8

                    # 録音終了状態の検証
                    if rec_status is None:
                        raise ValueError("署名付き MESA チャンクの生成には有効な rec_status が必要です")
                    try:
                        status_val = int(RecordingStatus(rec_status).value)
                    except (ValueError, TypeError):
                        raise ValueError(f"無効な録音状態指定です: {rec_status}")

                    # 80バイトヘッダの作成 (MESA v2)
                    header_80 = struct.pack(
                        MESA_V2_HEADER_FORMAT,
                        b"MESA",
                        2,
                        env_tag,
                        status_val,
                        key_id_8,
                        rec_uuid,
                        ts_utc,
                        self.samplerate,
                        self.channels,
                        bits_per_sample,
                        pcm_sha256,
                    )

                    # 32バイト HMAC-SHA256 署名の作成
                    sig_32 = hmac.new(hmac_key_bytes, header_80, hashlib.sha256).digest()

                    # 120バイト MESA チャンクの追記
                    chunk_header = struct.pack("<4sI", MESA_FOURCC, MESA_PAYLOAD_SIZE)
                    mesa_chunk = chunk_header + header_80 + sig_32

                    self.file.seek(44 + self.bytes_written)
                    self.file.write(mesa_chunk)
                    extra_chunk_size = MESA_TOTAL_CHUNK_LEN

            # 最終ヘッダの同期書き込み
            self._write_header(self.bytes_written, extra_chunk_size=extra_chunk_size)
            self.file.flush()
            try:
                os.fsync(self.file.fileno())
            except Exception:
                pass
        finally:
            self.file.close()
            self._is_closed = True

    @staticmethod
    def repair_wav_header(filepath: str) -> bool:
        """
        異常終了でヘッダのデータ長が未更新の MeSA WAV ファイルを安全に修復。
        
        【修復規約 (v5.1)】
        1. MeSA 生成の固定形式（44Bヘッダ: RIFF + WAVE + fmt + data）に一致することを確認。
           一致しない形式は「修復不可」としてファイルを変更せず保全。
        2. 末尾 120 バイトが MESA チャンク（FourCC 'mesa' かつ Size 112）か判定。
           - 正常合致する場合: 期待 PCM サイズ = total_size - 44 - 120。
             ヘッダが既に期待サイズと一致していれば修復不要（False）として 1 バイトも変更しない。
             未更新の場合は data_size と RIFFSize を更新し、MESA チャンクを温存。
           - MESA がない場合: 期待 PCM サイズ = total_size - 44。標準 WAV として修復。
        """
        if not os.path.exists(filepath):
            return False
        total_size = os.path.getsize(filepath)
        if total_size < 44:
            return False

        try:
            with open(filepath, "r+b") as f:
                header = f.read(44)
                if len(header) < 44:
                    return False

                # 厳格な MeSA 44バイト固定構造の検証
                riff_magic = header[0:4]
                wave_magic = header[8:12]
                fmt_magic = header[12:16]
                data_magic = header[36:40]

                if (riff_magic != b"RIFF" or wave_magic != b"WAVE" or
                    fmt_magic != b"fmt " or data_magic != b"data"):
                    # MeSA 標準形式と一致しないファイルは安易に書き換えず保全
                    return False

                fmt_chunk_size = struct.unpack("<I", header[16:20])[0]
                audio_format = struct.unpack("<H", header[20:22])[0]
                bitspersample = struct.unpack("<H", header[34:36])[0]
                if fmt_chunk_size != 16 or audio_format != 1 or bitspersample != 16:
                    return False

                curr_riff_size = struct.unpack("<I", header[4:8])[0]
                curr_data_size = struct.unpack("<I", header[40:44])[0]

                # 末尾 120 バイトの MESA チャンク検査
                has_mesa = False
                if total_size >= 44 + MESA_TOTAL_CHUNK_LEN:
                    f.seek(total_size - MESA_TOTAL_CHUNK_LEN)
                    tail_bytes = f.read(MESA_TOTAL_CHUNK_LEN)
                    if (len(tail_bytes) == MESA_TOTAL_CHUNK_LEN and
                        tail_bytes[0:4] == MESA_FOURCC and
                        struct.unpack("<I", tail_bytes[4:8])[0] == MESA_PAYLOAD_SIZE):
                        has_mesa = True

                if has_mesa:
                    expected_data_size = total_size - 44 - MESA_TOTAL_CHUNK_LEN
                    expected_riff_size = 36 + expected_data_size + MESA_TOTAL_CHUNK_LEN
                else:
                    expected_data_size = total_size - 44
                    expected_riff_size = 36 + expected_data_size

                # 既に期待値と一致している場合は修復不要（ファイルを一切変更しない）
                if curr_data_size == expected_data_size and curr_riff_size == expected_riff_size:
                    return False

                # ヘッダを安全に修復
                f.seek(4)
                f.write(struct.pack("<I", expected_riff_size))
                f.seek(40)
                f.write(struct.pack("<I", expected_data_size))
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass
                return True
        except Exception:
            return False

    @staticmethod
    def sign_existing_wav_file(
        filepath: str,
        env: str,
        key_info: dict,
        rec_uuid: Optional[bytes] = None,
        rec_status: Union[RecordingStatus, int] = RecordingStatus.INTERRUPTED,
    ) -> bool:
        """
        未確定の正常な MeSA PCM WAV ファイルに MESA v2 署名チャンク (120B) を安全に付与・確定する。
        クラッシュリカバリ時などで、開始証明（.meta）の検証に成功した音声の昇格・署名確定に使用。
        """
        if not os.path.exists(filepath):
            return False

        # env の Fail-Closed 厳格検証（PRODUCTION/PROD と TEST のみ許可）
        clean_env = str(env).strip().upper() if env else ""
        if clean_env in ("PRODUCTION", "PROD"):
            env_tag = 1
        elif clean_env == "TEST":
            env_tag = 2
        else:
            return False

        # rec_status の厳格検証
        try:
            status_val = int(RecordingStatus(rec_status).value)
        except (ValueError, TypeError):
            return False

        # 既存末尾 MESA チャンクの上書き再署名防止（破損・改ざん済みファイルの保護）
        try:
            total_size = os.path.getsize(filepath)
            if total_size >= 44 + MESA_TOTAL_CHUNK_LEN:
                with open(filepath, "rb") as tf:
                    tf.seek(total_size - MESA_TOTAL_CHUNK_LEN)
                    tail_bytes = tf.read(MESA_TOTAL_CHUNK_LEN)
                    if len(tail_bytes) >= 4 and tail_bytes[0:4] == MESA_FOURCC:
                        return False
        except Exception:
            return False

        # 1. WAV ヘッダの修復（データ長不整合があれば是正）
        SafeWaveWriter.repair_wav_header(filepath)

        # 2. WAV 解析（ヘッダ44B + PCM データ）
        try:
            with open(filepath, "r+b") as f:
                header = f.read(44)
                if (
                    len(header) < 44
                    or header[0:4] != b"RIFF"
                    or header[8:12] != b"WAVE"
                    or header[12:16] != b"fmt "
                    or header[36:40] != b"data"
                ):
                    return False

                fmt_chunk_size = struct.unpack("<I", header[16:20])[0]
                (
                    audio_format,
                    channels,
                    samplerate,
                    byterate,
                    blockalign,
                    bitspersample,
                ) = struct.unpack("<HHIIHH", header[20:36])
                data_size = struct.unpack("<I", header[40:44])[0]

                if (
                    fmt_chunk_size != 16
                    or audio_format != 1
                    or bitspersample != 16
                    or blockalign <= 0
                    or data_size % blockalign != 0
                ):
                    return False

                f.seek(44)
                pcm_bytes = f.read(data_size)
                if len(pcm_bytes) != data_size:
                    return False

                # PCM ハッシュ計算
                pcm_sha256 = hashlib.sha256(pcm_bytes).digest()

                # 鍵情報
                if not key_info or not isinstance(key_info, dict):
                    return False
                raw_key = key_info.get("hmac_key")
                raw_key_id = key_info.get("key_id")
                if not raw_key or not raw_key_id:
                    return False

                if isinstance(raw_key, str):
                    hmac_key_bytes = (
                        bytes.fromhex(raw_key) if len(raw_key) == 64 else raw_key.encode("utf-8")
                    )
                else:
                    hmac_key_bytes = raw_key

                if isinstance(raw_key_id, str):
                    key_id_bytes = (
                        bytes.fromhex(raw_key_id)
                        if len(raw_key_id) == 16
                        else raw_key_id.encode("utf-8")[:8]
                    )
                else:
                    key_id_bytes = raw_key_id[:8]

                key_id_8 = key_id_bytes.ljust(8, b"\x00")[:8]

                if not rec_uuid or len(rec_uuid) != 16:
                    rec_uuid = uuid.uuid4().bytes
                ts_utc = int(time.time() * 1000)

                # 80バイトヘッダ (MESA v2)
                header_80 = struct.pack(
                    MESA_V2_HEADER_FORMAT,
                    b"MESA",
                    2,
                    env_tag,
                    status_val,
                    key_id_8,
                    rec_uuid,
                    ts_utc,
                    samplerate,
                    channels,
                    bitspersample,
                    pcm_sha256,
                )

                # 32バイト署名
                sig_32 = hmac.new(hmac_key_bytes, header_80, hashlib.sha256).digest()
                chunk_header = struct.pack("<4sI", MESA_FOURCC, MESA_PAYLOAD_SIZE)
                mesa_chunk = chunk_header + header_80 + sig_32

                # 末尾（44 + data_size）に mesa_chunk を追記
                f.seek(44 + data_size)
                f.write(mesa_chunk)
                f.truncate()

                # RIFF ヘッダ更新 (riff_size = 36 + data_size + 120)
                f.seek(0)
                riff_size = 36 + data_size + MESA_TOTAL_CHUNK_LEN
                new_header = struct.pack(
                    "<4sI4s4sIHHIIHH4sI",
                    b"RIFF",
                    riff_size,
                    b"WAVE",
                    b"fmt ",
                    16,
                    1,
                    channels,
                    samplerate,
                    byterate,
                    blockalign,
                    bitspersample,
                    b"data",
                    data_size,
                )
                f.write(new_header)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass

            return True
        except Exception:
            return False

