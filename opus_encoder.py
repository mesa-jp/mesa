"""
MeSA OpusEncoder モジュール (完全寛容型 / 非LGPL / Python 3.14)
libopusenc (BSD-3-Clause) + ctypes + Python 標準ライブラリ (wave) による安全な Ogg Opus エンコーダー

【特徴】
1. LGPL 排除：soundfile / libsndfile を一切使用せず、BSD-3-Clause の libopusenc / opus / libogg を直接利用。
2. 完全オンメモリエンコード：`encode_pcm_to_opus_bytes()` は `ope_encoder_create_callbacks` を使用し、
   ディスクへ一時 `.ogg` ファイルを 1 バイトも書き出さずに Ogg Opus バイト列を生成（既定: 32 kbps / VOIP）。
3. コールバック安全ガード 3 点：
   - コールバック関数・構造体を `ope_encoder_destroy` 完了まで確実に生存保持。
   - コールバック内部を `try/except BaseException` で完全捕捉し、Python 例外が C 境界へ漏出するのを遮断。
   - 出力 `bytearray` へハード上限 (`max_output_bytes`) を課し、超過時は即非ゼロ返却でエンコード停止。
4. 入力ファイル不変性：入力 WAV ファイルは読み取り専用として扱い、変更・上書き・削除を絶対に行わない。
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
import wave

from encrypted_audio_container import secure_zero_bytearray

# Opus / libopusenc CTL 定数 (opus_defines.h / opusenc.h)
OPUS_SET_APPLICATION_REQUEST = 4000
OPUS_SET_BITRATE_REQUEST = 4002
OPUS_APPLICATION_VOIP = 2048

DEFAULT_OPUS_BITRATE = 32000
DEFAULT_OPUS_APPLICATION = OPUS_APPLICATION_VOIP
# 送信サイズ検証 (MAX_RAW_OPUS_FILE_BYTES = 20 MiB) に対し +1 MiB の安全上限
DEFAULT_MAX_OPUS_OUTPUT_BYTES = 21 * 1024 * 1024
# 1 回の ope_encoder_write で渡すフレーム数上限（一時 C バッファのメモリ増加を抑える）
_WRITE_CHUNK_FRAMES = 48000


class OpusOutputSizeExceededError(ValueError):
    """オンメモリ Ogg Opus 出力が安全上限 (`max_output_bytes`) を超過した場合に発生。"""


# DLL ディレクトリの探索と登録
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))

_BASE_DIRS = []
if getattr(sys, "frozen", False):
    if hasattr(sys, "_MEIPASS"):
        _BASE_DIRS.append(sys._MEIPASS)
    _BASE_DIRS.append(os.path.dirname(sys.executable))
_BASE_DIRS.append(_CURRENT_DIR)

_POSSIBLE_DLL_DIRS = []
for _b in _BASE_DIRS:
    _POSSIBLE_DLL_DIRS.append(os.path.join(_b, "lib"))
    _POSSIBLE_DLL_DIRS.append(_b)

DLL_DIR = None
for candidate in _POSSIBLE_DLL_DIRS:
    if os.path.exists(os.path.join(candidate, "opusenc.dll")):
        DLL_DIR = candidate
        break

_DLL_DIR_HANDLE = None
if DLL_DIR and hasattr(os, "add_dll_directory"):
    try:
        # GC による DLL 検索パス解除を防ぐためハンドルをモジュール変数に保持
        _DLL_DIR_HANDLE = os.add_dll_directory(DLL_DIR)
    except Exception:
        pass

# ライブラリのロード
if DLL_DIR:
    libogg = ctypes.CDLL(os.path.join(DLL_DIR, "libogg.dll"))
    libopus = ctypes.CDLL(os.path.join(DLL_DIR, "opus.dll"))
    libopusenc = ctypes.CDLL(os.path.join(DLL_DIR, "opusenc.dll"))
else:
    # システム PATH からのロードを試行
    libogg = ctypes.CDLL("libogg.dll")
    libopus = ctypes.CDLL("opus.dll")
    libopusenc = ctypes.CDLL("opusenc.dll")


class OpeComments(ctypes.Structure):
    pass


class OpeEncoder(ctypes.Structure):
    pass


OpeComments_p = ctypes.POINTER(OpeComments)
OpeEncoder_p = ctypes.POINTER(OpeEncoder)

OPE_WRITE_FUNC = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_ubyte),
    ctypes.c_int32,
)
OPE_CLOSE_FUNC = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_void_p,
)


class OpusEncCallbacks(ctypes.Structure):
    _fields_ = [
        ("write", OPE_WRITE_FUNC),
        ("close", OPE_CLOSE_FUNC),
    ]


libopusenc.ope_comments_create.restype = OpeComments_p
libopusenc.ope_comments_create.argtypes = []

libopusenc.ope_comments_add.restype = ctypes.c_int
libopusenc.ope_comments_add.argtypes = [OpeComments_p, ctypes.c_char_p, ctypes.c_char_p]

libopusenc.ope_comments_destroy.restype = None
libopusenc.ope_comments_destroy.argtypes = [OpeComments_p]

libopusenc.ope_encoder_create_file.restype = OpeEncoder_p
libopusenc.ope_encoder_create_file.argtypes = [
    ctypes.c_char_p,
    OpeComments_p,
    ctypes.c_int32,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_int),
]

libopusenc.ope_encoder_create_callbacks.restype = OpeEncoder_p
libopusenc.ope_encoder_create_callbacks.argtypes = [
    ctypes.POINTER(OpusEncCallbacks),
    ctypes.c_void_p,
    OpeComments_p,
    ctypes.c_int32,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_int),
]

# ope_encoder_ctl は C 可変長引数関数のため restype のみ設定し、呼び出し時に c_int を明示渡しする
libopusenc.ope_encoder_ctl.restype = ctypes.c_int

libopusenc.ope_encoder_write.restype = ctypes.c_int
libopusenc.ope_encoder_write.argtypes = [
    OpeEncoder_p,
    ctypes.POINTER(ctypes.c_short),
    ctypes.c_int,
]

libopusenc.ope_encoder_drain.restype = ctypes.c_int
libopusenc.ope_encoder_drain.argtypes = [OpeEncoder_p]

libopusenc.ope_encoder_destroy.restype = None
libopusenc.ope_encoder_destroy.argtypes = [OpeEncoder_p]

libopusenc.ope_strerror.restype = ctypes.c_char_p
libopusenc.ope_strerror.argtypes = [ctypes.c_int]


def _validate_pcm_params(
    raw_pcm: bytes | bytearray | memoryview,
    framerate: int,
    channels: int,
) -> int:
    """PCM 入力の共通検証を行い、総フレーム数 (nframes) を返す。"""
    if channels not in (1, 2):
        raise ValueError(f"モノラル (1) またはステレオ (2) のみサポートされています（現在: {channels} ch）")
    if framerate not in (8000, 12000, 16000, 24000, 48000):
        raise ValueError(f"Opus エンコーダーがサポートしないサンプリングレートです: {framerate} Hz")
    if not isinstance(raw_pcm, (bytes, bytearray, memoryview)):
        raise ValueError("raw_pcm は bytes / bytearray / memoryview である必要があります")
    if len(raw_pcm) == 0:
        raise ValueError("PCM データが空です (0 バイト)")

    frame_size_bytes = channels * 2  # 16-bit PCM
    if len(raw_pcm) % frame_size_bytes != 0:
        raise ValueError(
            f"PCM バイト長 ({len(raw_pcm)}) がフレーム境界 ({frame_size_bytes} バイト) の倍数ではありません"
        )
    return len(raw_pcm) // frame_size_bytes


def _decode_ope_error(err_code: int) -> str:
    raw_err_msg = libopusenc.ope_strerror(err_code)
    if raw_err_msg:
        return raw_err_msg.decode("utf-8", errors="replace")
    return "Unknown error"


def encode_pcm_to_opus_bytes(
    raw_pcm: bytes | bytearray | memoryview,
    framerate: int,
    channels: int,
    *,
    bitrate: int = DEFAULT_OPUS_BITRATE,
    application: int = DEFAULT_OPUS_APPLICATION,
    max_output_bytes: int = DEFAULT_MAX_OPUS_OUTPUT_BYTES,
) -> bytes:
    """16-bit PCM バイト列をディスク書込みゼロ（完全オンメモリ）で Ogg Opus バイト列へ圧縮する。

    `ope_encoder_create_callbacks` を使用し、既定で `32 kbps` + `OPUS_APPLICATION_VOIP` を設定する。
    """
    nframes = _validate_pcm_params(raw_pcm, framerate, channels)
    if type(bitrate) is not int or bitrate < 6000 or bitrate > 510000:
        raise ValueError(f"サポート外のビットレート指定です: {bitrate} bps")
    if type(max_output_bytes) is not int or max_output_bytes <= 0:
        raise ValueError(f"max_output_bytes は正の整数である必要があります: {max_output_bytes}")

    out_buf = bytearray()
    cb_errors: list[BaseException] = []
    size_exceeded = [False]
    close_called = [False]

    def _py_write_cb(_user_data, ptr, length: int) -> int:
        try:
            if length < 0:
                cb_errors.append(RuntimeError(f"libopusenc コールバックへ負の長さ ({length}) が渡されました"))
                return 1
            if length == 0:
                return 0
            if not ptr:
                cb_errors.append(RuntimeError("libopusenc コールバックへ NULL ポインタが渡されました"))
                return 1
            if len(out_buf) + length > max_output_bytes:
                size_exceeded[0] = True
                return 1
            out_buf.extend(ctypes.string_at(ptr, length))
            return 0
        except BaseException as exc:
            cb_errors.append(exc)
            return 1

    def _py_close_cb(_user_data) -> int:
        try:
            close_called[0] = True
            return 0
        except BaseException as exc:
            cb_errors.append(exc)
            return 1

    # ガード 1: コールバック関数・構造体を ope_encoder_destroy 完了まで確実にローカル束縛する
    write_cb = OPE_WRITE_FUNC(_py_write_cb)
    close_cb = OPE_CLOSE_FUNC(_py_close_cb)
    callbacks = OpusEncCallbacks(write=write_cb, close=close_cb)

    comments = libopusenc.ope_comments_create()
    if not comments:
        raise RuntimeError("libopusenc comments オブジェクトの作成に失敗しました")

    enc = None
    succeeded = False
    try:
        libopusenc.ope_comments_add(comments, b"ENCODER", b"MeSA-Permissive-Audio")

        err = ctypes.c_int(0)
        enc = libopusenc.ope_encoder_create_callbacks(
            ctypes.byref(callbacks),
            None,
            comments,
            framerate,
            channels,
            0,  # mapping family 0 (mono/stereo)
            ctypes.byref(err),
        )
        if not enc or err.value != 0:
            raise RuntimeError(
                f"libopusenc コールバック初期化失敗 (コード {err.value}): {_decode_ope_error(err.value)}"
            )

        app_rc = libopusenc.ope_encoder_ctl(
            enc,
            ctypes.c_int(OPUS_SET_APPLICATION_REQUEST),
            ctypes.c_int(application),
        )
        if app_rc != 0:
            raise RuntimeError(
                f"libopusenc OPUS_SET_APPLICATION 設定失敗 (コード {app_rc}): {_decode_ope_error(app_rc)}"
            )

        br_rc = libopusenc.ope_encoder_ctl(
            enc,
            ctypes.c_int(OPUS_SET_BITRATE_REQUEST),
            ctypes.c_int(bitrate),
        )
        if br_rc != 0:
            raise RuntimeError(
                f"libopusenc OPUS_SET_BITRATE 設定失敗 (コード {br_rc}): {_decode_ope_error(br_rc)}"
            )

        # 大容量 PCM の一括複製を避けるため固定チャンク単位で書き込む
        mv = memoryview(raw_pcm)
        frame_size_bytes = channels * 2
        frames_written = 0
        while frames_written < nframes:
            batch_frames = min(_WRITE_CHUNK_FRAMES, nframes - frames_written)
            byte_start = frames_written * frame_size_bytes
            byte_end = byte_start + batch_frames * frame_size_bytes
            chunk_samples = batch_frames * channels
            pcm_array = (ctypes.c_short * chunk_samples).from_buffer_copy(mv[byte_start:byte_end])
            try:
                res = libopusenc.ope_encoder_write(enc, pcm_array, batch_frames)
            finally:
                ctypes.memset(ctypes.addressof(pcm_array), 0, ctypes.sizeof(pcm_array))

            if size_exceeded[0]:
                raise OpusOutputSizeExceededError(
                    f"Ogg Opus 出力サイズが安全上限 ({max_output_bytes} B) を超過しました。"
                )
            if cb_errors:
                raise RuntimeError(f"libopusenc コールバック処理エラー: {cb_errors[0]}") from cb_errors[0]
            if res != 0:
                raise RuntimeError(
                    f"ope_encoder_write エラー (コード {res}): {_decode_ope_error(res)}"
                )
            frames_written += batch_frames

        drain_res = libopusenc.ope_encoder_drain(enc)
        if size_exceeded[0]:
            raise OpusOutputSizeExceededError(
                f"Ogg Opus 出力サイズが安全上限 ({max_output_bytes} B) を超過しました。"
            )
        if cb_errors:
            raise RuntimeError(f"libopusenc コールバック処理エラー: {cb_errors[0]}") from cb_errors[0]
        if drain_res != 0:
            raise RuntimeError(
                f"ope_encoder_drain エラー (コード {drain_res}): {_decode_ope_error(drain_res)}"
            )

        if len(out_buf) < 4 or out_buf[:4] != b"OggS":
            raise RuntimeError("libopusenc から有効な Ogg Opus ストリームが生成されませんでした。")

        result = bytes(out_buf)
        succeeded = True
        return result
    finally:
        # 必ず callbacks / write_cb / close_cb の生存中に destroy を完了させる
        if enc:
            libopusenc.ope_encoder_destroy(enc)
        libopusenc.ope_comments_destroy(comments)
        # destroy 完了後にコールバック参照を明示維持（最適化による早期解放防止）
        _ = (callbacks, write_cb, close_cb, close_called)
        secure_zero_bytearray(out_buf)
        if not succeeded:
            out_buf.clear()


def encode_pcm_to_opus_safe(
    raw_pcm: bytes,
    framerate: int,
    channels: int,
    opus_path: str,
) -> int:
    """
    [レガシー互換] 検証済みの 16-bit PCM 生バイト列を libopusenc 経由で Ogg Opus ファイルへ書き出す。
    新規処理では一時ファイルを作成しない `encode_pcm_to_opus_bytes()` を使用すること。
    """
    nframes = _validate_pcm_params(raw_pcm, framerate, channels)

    out_dir = os.path.dirname(os.path.abspath(opus_path))
    if not os.path.exists(out_dir):
        os.makedirs(out_dir, exist_ok=True)

    comments = libopusenc.ope_comments_create()
    if not comments:
        raise RuntimeError("libopusenc comments オブジェクトの作成に失敗しました")
    libopusenc.ope_comments_add(comments, b"ENCODER", b"MeSA-Permissive-Audio")

    err = ctypes.c_int(0)
    enc = libopusenc.ope_encoder_create_file(
        opus_path.encode("utf-8"),
        comments,
        framerate,
        channels,
        0,  # mapping family 0 (mono/stereo)
        ctypes.byref(err),
    )
    if not enc or err.value != 0:
        err_msg = _decode_ope_error(err.value)
        libopusenc.ope_comments_destroy(comments)
        raise RuntimeError(f"libopusenc 初期化失敗 (コード {err.value}): {err_msg}")

    succeeded = False
    try:
        total_samples = nframes * channels
        pcm_array = (ctypes.c_short * total_samples).from_buffer_copy(raw_pcm)
        res = libopusenc.ope_encoder_write(enc, pcm_array, nframes)
        if res != 0:
            raise RuntimeError(f"ope_encoder_write エラー: コード {res}")
        drain_res = libopusenc.ope_encoder_drain(enc)
        if drain_res != 0:
            raise RuntimeError(f"ope_encoder_drain エラー: コード {drain_res}")
        succeeded = True
    finally:
        # Windows ではファイルハンドル解放後に削除する必要があるため先に destroy する
        libopusenc.ope_encoder_destroy(enc)
        libopusenc.ope_comments_destroy(comments)
        if not succeeded and os.path.exists(opus_path):
            for attempt in range(5):
                try:
                    os.remove(opus_path)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    if attempt < 4:
                        time.sleep(0.03 + 0.02 * attempt)

    return os.path.getsize(opus_path)


def encode_wav_to_opus_safe(wav_path: str, opus_path: str) -> int:
    """
    [レガシー互換] 16-bit PCM WAV を libopusenc 経由で安全に Ogg Opus ファイルへ変換する。
    """
    if not os.path.exists(wav_path):
        raise FileNotFoundError(f"入力 WAV ファイルが見つかりません: {wav_path}")

    with wave.open(wav_path, "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()

        if sampwidth != 2:
            raise ValueError(f"16-bit PCM WAV のみサポートされています（現在: {sampwidth * 8} bits）")

        raw_pcm = wf.readframes(nframes)

    return encode_pcm_to_opus_safe(
        raw_pcm=raw_pcm,
        framerate=framerate,
        channels=channels,
        opus_path=opus_path,
    )
